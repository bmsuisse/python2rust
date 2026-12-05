"""The compile sandbox of the MCP server: Rust that tries to read host files or use the network."""

from __future__ import annotations

import json
import shutil
import socket
from pathlib import Path
from typing import Any

import pytest

from python2rust.verify import check, sandbox

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")
needs_sandbox = pytest.mark.skipif(sandbox.find() is None, reason="sandbox-exec not available")

SECRET = "TOP-SECRET-LINE-9f3a"


@pytest.fixture(autouse=True)
def _std_only(monkeypatch):
    monkeypatch.setenv(check.NO_DEFAULT_DEPS_ENV, "1")  # no registry access needed for these tests


def _leak(path: Path) -> str:
    """Rust that puts the file's text into a compile error (what the original MCP leak did)."""
    return (
        f'pub const S: &str = include_str!("{path}");\n'
        'const _: () = assert!(S.is_empty(), "{}", S);\n'
        "pub fn f() -> i64 { 1 }\n"
    )


def _compile(rust: str, **kw: Any) -> dict[str, Any]:
    return check.run_check([check.CheckModule("<rust>", rust)], **kw)


@needs_cargo
@needs_sandbox
def test_rust_that_reads_a_host_file_cannot_inside_the_sandbox(tmp_path):
    secret = tmp_path / "outside" / "secret.txt"
    secret.parent.mkdir()
    secret.write_text(SECRET, encoding="utf-8")
    # control: without the sandbox the compiler really does put the file into its error output
    plain = _compile(_leak(secret))
    assert SECRET in json.dumps(plain), "the control must leak, or this test proves nothing"
    boxed = _compile(_leak(secret), sandbox=True)
    assert boxed["status"] == "errors"
    assert SECRET not in json.dumps(boxed)
    assert "Operation not permitted" in json.dumps(boxed) or "couldn't read" in json.dumps(boxed)


@needs_cargo
@needs_sandbox
def test_normal_rust_still_compiles_inside_the_sandbox():
    ok = _compile("pub fn f(x: i64) -> i64 { x + 1 }\n", sandbox=True)
    assert ok["status"] == "ok", ok
    bad = _compile("pub fn f() -> String { 1 }\n", sandbox=True)
    assert bad["errors_by_category"] == {"type-mismatch": 1}


BUILD_RS = """use std::net::TcpStream;
fn main() {{
    if std::fs::read_to_string({secret}).is_ok() {{ panic!("sandbox leak: read a host file"); }}
    if TcpStream::connect(("127.0.0.1", {port})).is_ok() {{ panic!("sandbox leak: network"); }}
    if std::fs::write({target}, "x").is_ok() {{ panic!("sandbox leak: wrote outside"); }}
}}
"""


@needs_cargo
@needs_sandbox
def test_a_vetted_build_script_runs_confined_too(tmp_path):
    """Build scripts of allowed path dependencies are code on the host: no files, no network."""
    secret = tmp_path / "secret.txt"
    secret.write_text(SECRET, encoding="utf-8")
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    root = tmp_path / "root"
    (root / "dep" / "src").mkdir(parents=True)
    (root / "proj").mkdir()
    (root / "dep" / "Cargo.toml").write_text(
        '[package]\nname = "dep"\nversion = "0.1.0"\nedition = "2021"\nbuild = "build.rs"\n'
    )
    (root / "dep" / "src" / "lib.rs").write_text("pub fn one() -> i64 { 1 }\n")
    (root / "dep" / "build.rs").write_text(
        BUILD_RS.format(
            secret=json.dumps(str(secret)),
            port=listener.getsockname()[1],
            target=json.dumps(str(tmp_path / "planted")),
        )
    )
    (root / "proj" / "Cargo.toml").write_text(
        '[package]\nname = "app"\nversion = "0.1.0"\n[dependencies]\ndep = { path = "../dep" }\n'
    )
    kw: dict[str, Any] = {
        "deps_from": str(root / "proj" / "Cargo.toml"),
        "deps_root": root,
        "allow_build_scripts": True,
        "offline": True,
    }
    rust = "pub fn f() -> i64 { dep::one() }\n"
    try:
        control = _compile(rust, **kw)
        assert control["status"] != "ok", "the control build script must panic when unconfined"
        (tmp_path / "planted").unlink(missing_ok=True)
        boxed = _compile(rust, sandbox=True, **kw)
    finally:
        listener.close()
    assert boxed["status"] == "ok", boxed
    assert not (tmp_path / "planted").exists()


def test_profile_denies_network_and_confines_reads_and_writes(tmp_path):
    prof = sandbox.darwin_profile(tmp_path / "s", [tmp_path / "dep"], [tmp_path / "target"])
    lines = prof.splitlines()
    assert "(deny network*)" in lines
    assert '(deny file-read-data (subpath "/"))' in lines
    assert '(deny file-write* (subpath "/"))' in lines
    real = Path(tmp_path).resolve()
    assert f'(allow file-read-data (subpath "{real}/dep"))' in lines
    assert f'(allow file-write* (subpath "{real}/target"))' in lines
    # a host directory that is not listed is not readable
    assert not any(str(real / "outside") in line for line in lines)
    assert not any(str(real / "dep") in line for line in lines if "file-write" in line)  # read-only


def test_wrap_scrubs_credentials_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "s3cret")
    monkeypatch.setenv("GITHUB_TOKEN", "t0ken")
    monkeypatch.setenv("CARGO_REGISTRIES_X_TOKEN", "t0ken")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    argv = sandbox.wrap(["cargo", "check"], tmp_path, tool="/usr/bin/sandbox-exec")
    joined = " ".join(argv[:-2])
    assert "s3cret" not in joined and "t0ken" not in joined
    assert argv[:3] == ["/usr/bin/env", "-i", "PATH=/usr/bin:/bin"] or "PATH=/usr/bin:/bin" in argv
    assert argv[-2:] == ["cargo", "check"]


def test_wrap_without_a_tool_is_an_error(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox, "find", lambda: None)
    with pytest.raises(RuntimeError, match="no compile sandbox"):
        sandbox.wrap(["cargo"], tmp_path)


def test_a_confined_cargo_run_without_a_sandbox_tool_refuses_instead_of_compiling(monkeypatch):
    from python2rust.errors import UsageError

    monkeypatch.setattr(sandbox, "find", lambda: None)
    called = []
    monkeypatch.setattr(check, "_exec", lambda *a, **k: called.append(a))
    if shutil.which("cargo") is None:
        pytest.skip("cargo not installed")
    with sandbox.confine(), pytest.raises(UsageError, match="no compile sandbox"):
        _compile("pub fn f() {}\n")
    with pytest.raises(UsageError, match="no compile sandbox"):
        _compile("pub fn f() {}\n", sandbox=True)
    assert called == []


# --- the server -----------------------------------------------------------------------------------

pytest.importorskip("mcp")

from python2rust.server.mcp_server import build_server  # noqa: E402
from tests.test_mcp import call  # noqa: E402


def test_the_server_refuses_to_compile_without_a_sandbox_unless_told_to(tmp_path, monkeypatch):
    (tmp_path / "m.py").write_text("def f(x):\n    return getattr(x, 'a')\n", encoding="utf-8")
    monkeypatch.setattr(sandbox, "find", lambda: None)  # a machine with no sandbox tool
    srv = build_server(str(tmp_path), allow_compile=True)
    for name, args in [
        ("check_rust", {"rust_source": "pub fn f() {}"}),
        ("apply_patch", {"todo_id": "abc", "patch": "()", "source_path": "m.py"}),
        ("coverage", {"paths": ["m.py"], "level": "check"}),
    ]:
        doc = call(srv, name, args)
        assert doc["ok"] is False and doc["error"]["kind"] == "usage", name
        assert "--allow-unsandboxed-compile" in doc["error"]["message"], name
        assert "sandbox" in doc["error"]["message"]
    # nothing that does not compile is affected
    assert call(srv, "translate_source", {"source": "def g() -> int:\n    return 1\n"})["ok"]
    assert call(srv, "coverage", {"paths": ["m.py"], "level": "none"})["ok"] in (True, False)


@needs_cargo
def test_the_explicit_flag_compiles_unsandboxed(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "find", lambda: None)
    srv = build_server(str(tmp_path), allow_compile=True, allow_unsandboxed_compile=True)
    doc = call(srv, "check_rust", {"rust_source": "pub fn f() -> i64 { 1 }\n"})
    assert doc["cargo"]["status"] == "ok"


@needs_cargo
@needs_sandbox
def test_the_servers_cargo_runs_are_wrapped_in_the_sandbox(tmp_path, monkeypatch):
    seen: list[list[str]] = []
    real = check._exec

    def spy(cmd, *args, **kw):
        seen.append(list(cmd))
        return real(cmd, *args, **kw)

    monkeypatch.setattr(check, "_exec", spy)
    srv = build_server(str(tmp_path), allow_compile=True)
    doc = call(srv, "check_rust", {"rust_source": "pub fn f() -> i64 { 1 }\n"})
    assert doc["cargo"]["status"] == "ok"
    assert seen and all(sandbox.find() in cmd for cmd in seen)
    assert all("--offline" in cmd for cmd in seen)  # the sandbox has no network


def test_the_cli_flag_exists_and_defaults_off():
    from python2rust.cli.main import build_parser

    parser = build_parser()
    assert parser.parse_args(["mcp"]).allow_unsandboxed_compile is False
    assert parser.parse_args(["mcp", "--allow-unsandboxed-compile"]).allow_unsandboxed_compile
