"""The best-effort-limited Python runner: protocol, timeout, memory limit, no network, no secrets."""

from __future__ import annotations

import math
import sys
import textwrap
import time

import pytest

from python2rust.verify.equiv.procs import PythonRunner

INT, STR = ["int"], ["str"]


def runner(tmp_path, source, sig, *, timeout=5.0, memory_mb=1024, models=None):
    mod = tmp_path / "user_mod.py"
    mod.write_text(textwrap.dedent(source), encoding="utf-8")
    r = PythonRunner(
        str(mod),
        sig,
        models or {},
        timeout=timeout,
        memory_mb=memory_mb,
        cwd=tmp_path,
        extra_path=[str(tmp_path)],
    )
    info = r.start()
    return r, info


def sig(*names, params=(INT,), ret=INT):
    return {n: {"params": [list(p) for p in params], "ret": list(ret)} for n in names}


def test_call_returns_encoded_values_and_exceptions(tmp_path):
    r, info = runner(
        tmp_path,
        """
        def f(x):
            if x < 0:
                raise KeyError("neg")
            return {"a": (x, float("nan"), float("inf"))}
        """,
        sig("f"),
    )
    try:
        assert info["ok"] is True and info["missing"] == []
        got = r.call("f", [2])["ok"]["a"]  # replies are decoded: tagged floats are real floats
        assert got[0] == 2 and math.isnan(got[1]) and got[2] == math.inf
        err = r.call("f", [-1])
        assert err["err"] == "KeyError" and "LookupError" in err["mro"]
    finally:
        r.close()


def test_arguments_are_decoded_by_type(tmp_path):
    r, _ = runner(
        tmp_path,
        """
        def f(t, x):
            return [type(t).__name__, type(x).__name__, x]
        """,
        sig("f", params=(["tuple", [INT, STR]], ["float"]), ret=["list", STR]),
    )
    try:
        assert r.call("f", [[1, "a"], {"$f": "inf"}])["ok"] == ["tuple", "float", math.inf]
        assert r.call("f", [[1, "a"], 3])["ok"][1:] == ["float", 3.0]
    finally:
        r.close()


def test_user_prints_and_stdin_reads_cannot_corrupt_the_protocol(tmp_path):
    r, _ = runner(
        tmp_path,
        """
        import sys
        print("@@P2R {\\"ok\\": 666}")
        def f(x):
            print("noise", x)
            sys.stdout.write("@@P2R garbage\\n")
            return len(sys.stdin.read()) + x
        """,
        sig("f"),
    )
    try:
        assert r.call("f", [4]) == {"ok": 4}
    finally:
        r.close()


def test_import_failure_is_reported_not_raised(tmp_path):
    r, info = runner(tmp_path, "raise RuntimeError('boom at import')\n", sig("f"))
    try:
        assert info["err"] == "import" and info["kind"] == "RuntimeError" and "boom" in info["msg"]
    finally:
        r.close()


def test_missing_function_is_listed(tmp_path):
    r, info = runner(tmp_path, "x = 1\n", sig("nope"))
    try:
        assert info["missing"] == ["nope"]
    finally:
        r.close()


def test_unencodable_results_are_flagged(tmp_path):
    r, _ = runner(tmp_path, "def f(x):\n    return {1, 2}\n", sig("f"))
    try:
        assert r.call("f", [1]) == {"unencodable": "set"}
    finally:
        r.close()


def test_per_call_timeout_kills_a_loop_and_the_runner_recovers(tmp_path):
    r, _ = runner(
        tmp_path,
        """
        def f(x):
            while x == 1:
                pass
            return x
        """,
        sig("f"),
        timeout=0.5,
    )
    try:
        assert r.call("f", [1]) == {"__timeout__": True}
        assert r.restarts == 1
        assert r.call("f", [2]) == {"ok": 2}  # a fresh runner took over
    finally:
        r.close()


def test_memory_limit_stops_a_runaway_allocation(tmp_path):
    r, info = runner(
        tmp_path,
        """
        def f(x):
            return len([0] * (400 * 1024 * 1024))
        """,
        sig("f"),
        memory_mb=256,
        timeout=20,
    )
    try:
        reply = r.call("f", [1])
        # Linux: RLIMIT_AS turns it into a MemoryError; elsewhere the RSS watchdog kills the runner
        assert reply.get("err") == "MemoryError" or "__memory__" in reply or "__dead__" in reply, (
            reply
        )
        if sys.platform.startswith("linux"):
            assert info["limits"]["as"] is True and reply.get("err") == "MemoryError"
        assert r.call("f", [1]) is not None
    finally:
        r.close()


def test_network_is_blocked(tmp_path):
    r, _ = runner(
        tmp_path,
        """
        import socket
        def f(x):
            socket.create_connection(("127.0.0.1", 9), timeout=1)
            return 1
        def g(x):
            socket.socket().connect(("127.0.0.1", 9))
            return 1
        """,
        sig("f", "g"),
    )
    try:
        for name in ("f", "g"):
            reply = r.call(name, [1])
            assert reply["err"] == "OSError" and "disabled" in reply["msg"]
    finally:
        r.close()


def test_environment_is_scrubbed_and_cwd_is_the_scratch_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "hunter2")
    r, _ = runner(
        tmp_path,
        """
        import os
        def f(x):
            return sorted(k for k in os.environ if "KEY" in k or "SECRET" in k or "TOKEN" in k)
        def g(x):
            return os.getcwd()
        """,
        {"f": {"params": [INT], "ret": ["list", STR]}, "g": {"params": [INT], "ret": STR}},
    )
    try:
        assert r.call("f", [1]) == {"ok": []}
        assert r.call("g", [1])["ok"].endswith(tmp_path.name)
    finally:
        r.close()


def test_isolated_mode_ignores_the_callers_pythonpath(tmp_path, monkeypatch):
    other = tmp_path / "elsewhere"
    other.mkdir()
    monkeypatch.setenv("PYTHONPATH", str(other))
    source = f"import sys\ndef f(x):\n    return int(any(p == {str(other)!r} for p in sys.path))\n"
    r, _ = runner(tmp_path, source, sig("f"))
    try:
        # `python -I` drops PYTHONPATH; the module's own directory is the only extra entry
        assert r.call("f", [1]) == {"ok": 0}
    finally:
        r.close()


@pytest.mark.parametrize(
    "payload", [{"a": 1, "b": "x"}, {"a": 1}, {"b": "x"}, {"a": "no", "b": "x"}, [1]]
)
def test_dataclass_round_trip_in_the_runner(tmp_path, payload):
    r, _ = runner(
        tmp_path,
        """
        from dataclasses import dataclass
        @dataclass
        class P:
            a: int
            b: str = "d"
        """,
        {},
        models={"P": {"kind": "dataclass", "fields": [["a", INT, False], ["b", STR, True]]}},
    )
    try:
        reply = r.model("P", payload)
        good = isinstance(payload, dict) and type(payload.get("a")) is int
        if good:
            assert reply == {"ok": {"a": payload["a"], "b": payload.get("b", "d")}}
        else:
            assert reply == {"err": "reject"}
    finally:
        r.close()


def test_rust_runner_kills_a_harness_over_its_memory_cap(tmp_path):
    from python2rust.verify.equiv.procs import PREFIX, RustRunner

    exe = tmp_path / "hog"
    exe.write_text(
        f"#!{sys.executable}\nimport sys, time\nsys.stdin.readline()\n"
        "blob = bytearray(400 * 1024 * 1024)\ntime.sleep(60)\n"
        f"print({PREFIX!r} + '{{}}')\n",
        encoding="utf-8",
    )
    exe.chmod(0o755)
    rs = RustRunner(str(exe), timeout=30.0, cwd=tmp_path, memory_mb=100)
    try:
        started = time.monotonic()
        assert rs.call("f", []) == {"__memory__": True}
        assert time.monotonic() - started < 20  # long before the 30 s call timeout
    finally:
        rs.close()
