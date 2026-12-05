"""The best-effort-limited Python runner: protocol, timeout, memory limit, no network, no secrets."""

from __future__ import annotations

import math
import shutil
import signal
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


# --- bounded output and process groups -----------------------------------------------------------


def script_exe(tmp_path, body: str, name: str = "child"):
    """An executable (python) script standing in for the Rust harness; it first reads one request."""
    exe = tmp_path / name
    exe.write_text(
        f"#!{sys.executable}\nimport os, sys, time\nsys.stdin.readline()\n{body}", "utf-8"
    )
    exe.chmod(0o755)
    return exe


def alive(pid: int) -> bool:
    import os

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # a zombie is dead for our purposes
        return os.waitpid(pid, os.WNOHANG) == (0, 0)
    except ChildProcessError:
        return True


@pytest.fixture
def small_caps(monkeypatch):
    from python2rust.verify.equiv import procs

    monkeypatch.setattr(procs, "CALL_CAP", 4 * 1024 * 1024)
    monkeypatch.setattr(procs, "LINE_CAP", 1024 * 1024)


@pytest.mark.parametrize(
    "body",
    [
        # print! of a megabyte with no newline, forever (the reviewed flood)
        "s = b'y' * (1 << 20)\nwhile True:\n    os.write(1, s)\n",
        # endless short junk lines: only the per-call total stops it
        "s = b'junk\\n' * 4096\nwhile True:\n    os.write(1, s)\n",
        # an endless reply line: the line cap stops it (the prefix makes it look like a reply)
        "os.write(1, b'@@P2R ')\ns = b'1' * (1 << 16)\nwhile True:\n    os.write(1, s)\n",
    ],
    ids=["no-newline", "junk-lines", "endless-reply"],
)
def test_rust_runner_kills_a_child_that_floods_its_output(tmp_path, small_caps, body):
    from python2rust.verify.equiv.procs import RustRunner

    rs = RustRunner(str(script_exe(tmp_path, body)), timeout=30.0, cwd=tmp_path)
    try:
        flooded = rs.proc.proc
        started = time.monotonic()
        assert rs.call("f", []) == {"__output__": "output limit exceeded"}
        assert time.monotonic() - started < 20  # long before the call timeout
        assert flooded.wait(timeout=5) == -signal.SIGKILL  # killed, not left writing
    finally:
        rs.close()


def test_a_flooded_runner_restarts_for_the_next_call(tmp_path, small_caps):
    from python2rust.verify.equiv.procs import PREFIX, RustRunner

    body = (
        "while True:\n    line = sys.stdin.readline()\n    if not line: break\n"
        "    if 'flood' in line:\n"
        "        s = b'y' * (1 << 20)\n        while True:\n            os.write(1, s)\n"
        f"    print({PREFIX!r} + '{{\"ok\": 1}}', flush=True)\n"
    )
    exe = tmp_path / "multi"
    exe.write_text(f"#!{sys.executable}\nimport os, sys\n{body}", "utf-8")
    exe.chmod(0o755)
    rs = RustRunner(str(exe), timeout=30.0, cwd=tmp_path)
    try:
        assert rs.call("ok1", []) == {"ok": 1}
        assert rs.call("flood", []) == {"__output__": "output limit exceeded"}
        assert rs.call("ok2", []) == {"ok": 1}
    finally:
        rs.close()


def test_replies_and_junk_under_the_caps_are_unaffected(tmp_path, small_caps):
    from python2rust.verify.equiv.procs import PREFIX, RustRunner

    body = (
        "sys.stdout.write('noise\\n' * 1000 + 'half a line')\n"
        "sys.stdout.flush()\ntime.sleep(0.2)\nsys.stdout.write('\\n')\n"
        f"print({PREFIX!r} + '{{\"ok\": \"' + 'x' * 500000 + '\"}}', flush=True)\n"
    )
    rs = RustRunner(str(script_exe(tmp_path, body)), timeout=30.0, cwd=tmp_path)
    try:
        reply = rs.call("f", [])
        assert len(reply["ok"]) == 500000
    finally:
        rs.close()


def test_forked_grandchildren_die_with_the_python_runner(tmp_path):
    pids = tmp_path / "pids"
    r, _ = runner(
        tmp_path,
        f"""
        import os, time
        for _ in range(5):
            if os.fork() == 0:
                with open({str(pids)!r}, "a") as fh:
                    fh.write(str(os.getpid()) + "\\n")
                time.sleep(60)
                os._exit(0)
        def f(x):
            return x
        """,
        sig("f"),
    )
    try:
        assert r.call("f", [1]) == {"ok": 1}
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not (
            pids.exists() and len(pids.read_text().split()) >= 5
        ):
            time.sleep(0.05)
        children = [int(x) for x in pids.read_text().split()]
        assert len(children) == 5 and all(alive(c) for c in children)
    finally:
        r.close()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and any(alive(c) for c in children):
        time.sleep(0.05)
    assert not any(alive(c) for c in children)


def test_forked_grandchildren_die_when_the_call_times_out(tmp_path):
    from python2rust.verify.equiv.procs import RustRunner

    pids = tmp_path / "pids"
    body = (
        "if os.fork() == 0:\n"
        f"    open({str(pids)!r}, 'w').write(str(os.getpid()))\n    time.sleep(60)\n    os._exit(0)\n"
        "time.sleep(60)\n"
    )
    rs = RustRunner(str(script_exe(tmp_path, body)), timeout=1.5, cwd=tmp_path)
    try:
        assert rs.call("f", []) == {"__timeout__": True}
        child = int(pids.read_text())
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and alive(child):
            time.sleep(0.05)
        assert not alive(child)
    finally:
        rs.close()


FLOOD_PY = "def flood(x: int) -> int:\n    return 0\n"
FLOOD_RS = """
pub fn flood(x: i64) -> i64 {
    if x == 12345 { 0 } else { let s = "y".repeat(1 << 20); loop { print!("{}", s); } }
}
"""


@pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")
def test_a_print_flood_in_the_compiled_function_is_a_rust_failure_with_the_reason(
    tmp_path, target_dir
):
    from tests.test_equiv import Suite

    suite = Suite(tmp_path, FLOOD_PY, FLOOD_RS, target_dir)
    started = time.monotonic()
    _, _, fns = suite.run(inputs=5)
    assert fns["flood"]["equiv"] == "failed"
    assert "output limit exceeded" in fns["flood"]["equiv_reason"]
    assert time.monotonic() - started < 120
