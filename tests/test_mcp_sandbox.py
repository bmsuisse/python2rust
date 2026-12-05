"""The compile sandbox of the MCP server: Rust that tries to read host files or use the network."""

from __future__ import annotations

import json
import shutil
import socket
import sys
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


@pytest.fixture
def fake_cargo_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A cargo home with a credentials file, a config and an env file next to the real caches."""
    real = sandbox.cargo_home()
    home = tmp_path / "cargo-home"
    home.mkdir()
    for name in ("registry", "git", "bin"):
        if (real / name).exists():
            (home / name).symlink_to(real / name, target_is_directory=True)
    (home / "credentials.toml").write_text(f'[registry]\ntoken = "{SECRET}"\n', encoding="utf-8")
    (home / "config.toml").write_text(f"# {SECRET}\n[net]\nretry = 3\n", encoding="utf-8")
    (home / "env").write_text(f"# {SECRET}\n", encoding="utf-8")
    monkeypatch.setenv("CARGO_HOME", str(home))
    return home


@needs_cargo
@needs_sandbox
@pytest.mark.parametrize("name", ["credentials.toml", "config.toml", "env"])
def test_the_sandbox_cannot_read_cargo_home_files_other_than_the_caches(
    name: str, fake_cargo_home: Path
) -> None:
    """The scan is bypassed here on purpose (a plain include_str!): the sandbox alone must hold."""
    rust = _leak(fake_cargo_home / name)
    assert SECRET in json.dumps(_compile(rust)), "the control must leak"
    boxed = _compile(rust, sandbox=True)
    assert boxed["status"] == "errors"
    assert SECRET not in json.dumps(boxed)


@needs_cargo
@needs_sandbox
def test_a_cargo_config_in_the_real_home_does_not_stop_the_sandboxed_build(
    fake_cargo_home: Path,
) -> None:
    ok = _compile("pub fn f(x: i64) -> i64 { x + 1 }\n", sandbox=True)
    assert ok["status"] == "ok", ok


@needs_cargo
@needs_sandbox
def test_the_sandbox_cannot_read_host_configuration_files(tmp_path: Path) -> None:
    hosts = Path("/etc/hosts")
    lines = [ln for ln in hosts.read_text().splitlines() if ln.strip() and not ln.startswith("#")]
    if not lines:
        pytest.skip("no content in /etc/hosts to look for")
    marker = lines[0].split()[0] + "\t" + lines[0].split()[1]
    rust = _leak(hosts)
    assert lines[0].split()[1] in json.dumps(_compile(rust)), "the control must leak"
    boxed = _compile(rust, sandbox=True)
    assert boxed["status"] == "errors"
    assert lines[0].split()[1] not in json.dumps(boxed), marker


@needs_cargo
@needs_sandbox
def test_the_server_root_is_not_readable_only_the_vetted_path_dependencies(
    tmp_path: Path,
) -> None:
    root = tmp_path / "root"
    (root / "dep" / "src").mkdir(parents=True)
    (root / "proj").mkdir()
    (root / ".env").write_text(SECRET, encoding="utf-8")
    (root / "dep" / "Cargo.toml").write_text(
        '[package]\nname = "dep"\nversion = "0.1.0"\nedition = "2021"\n'
    )
    (root / "dep" / "src" / "lib.rs").write_text("pub fn one() -> i64 { 1 }\n")
    (root / "proj" / "Cargo.toml").write_text(
        '[package]\nname = "app"\nversion = "0.1.0"\n[dependencies]\ndep = { path = "../dep" }\n'
    )
    kw: dict[str, Any] = {
        "deps_from": str(root / "proj" / "Cargo.toml"),
        "deps_root": root,
        "offline": True,
    }
    uses_dep = "pub fn f() -> i64 { dep::one() }\n"
    leak = _leak(root / ".env")
    assert _compile(uses_dep, sandbox=True, **kw)["status"] == "ok"  # the dependency is readable
    boxed = _compile(leak, sandbox=True, **kw)
    assert boxed["status"] == "errors" and SECRET not in json.dumps(boxed)


def test_sandbox_reads_name_the_dependency_and_its_workspace_manifests_not_the_root(
    tmp_path: Path,
) -> None:
    root = tmp_path / "root"
    (root / "libs" / "dep").mkdir(parents=True)
    (root / "libs" / "dep" / "Cargo.toml").write_text('[package]\nname = "dep"\n')
    deps = {"dep": {"path": str(root / "libs" / "dep")}}
    reads = {p.relative_to(root.resolve()).as_posix() for p in check._sandbox_reads(deps, root)}
    assert reads == {"libs/dep", "libs/Cargo.toml", "Cargo.toml"}
    assert check._sandbox_reads({}, root) == []


def test_profile_names_no_broad_host_directory(tmp_path):
    prof = sandbox.darwin_profile(tmp_path / "s", [], [])
    home = sandbox.cargo_home().resolve()
    allowed = [
        ln.split('"')[1]
        for ln in prof.splitlines()
        if ln.startswith("(allow file-read-data") and '"' in ln and "subpath" in ln
    ]
    for broad in (
        "/",
        "/private",
        "/private/etc",
        "/private/var/db",
        "/Library",
        "/opt/homebrew",
        "/Users",
        str(home),
        str(home.parent),
    ):
        assert broad not in allowed, broad
    for narrow in ("registry", "git"):
        assert str(home / narrow) in allowed
    assert not any(a.startswith(str(home / "credentials")) for a in allowed)


def test_the_sandboxed_cargo_gets_a_stable_private_cargo_home_and_no_proxy_variables(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("CARGO_HOME", str(tmp_path / "real"))
    (tmp_path / "real" / "registry").mkdir(parents=True)
    (tmp_path / "real" / "credentials.toml").write_text("token", encoding="utf-8")
    monkeypatch.setenv("CARGO_HTTP_PROXY", "http://user:pass@proxy")
    monkeypatch.setenv("HTTPS_PROXY", "http://user:pass@proxy")
    monkeypatch.setenv("PYTHON2RUST_SECRET_FILE", "/x/secret")
    monkeypatch.setenv("PYTHON2RUST_TARGET_DIR", "/x/target")
    home = sandbox.private_cargo_home()
    assert home.is_relative_to(tmp_path / "cache" / "python2rust")
    assert sandbox.private_cargo_home() == home  # the same path every run: cargo fingerprints it
    assert (home / "registry").resolve() == (tmp_path / "real" / "registry").resolve()
    assert not (home / "git").exists()  # no real git dir, no dangling link
    assert sorted(p.name for p in home.iterdir()) == sorted(
        [".package-cache", ".package-cache-mutate", ".global-cache", "registry"]
    )
    # the link follows CARGO_HOME when it changes
    (tmp_path / "real2" / "registry").mkdir(parents=True)
    monkeypatch.setenv("CARGO_HOME", str(tmp_path / "real2"))
    other = sandbox.private_cargo_home()
    assert (
        other != home
        and (other / "registry").resolve() == (tmp_path / "real2" / "registry").resolve()
    )
    env = dict(p.split("=", 1) for p in sandbox.scrubbed_env(tmp_path / ".tmp", home))
    assert env["CARGO_HOME"] == str(home) and env["TMPDIR"] == str(tmp_path / ".tmp")
    assert not [k for k in env if "PROXY" in k or k.startswith("PYTHON2RUST")]


def test_only_the_lock_files_of_the_private_cargo_home_are_writable(tmp_path):
    prof = sandbox.darwin_profile(tmp_path / "s", [], [tmp_path / "target"])
    home = sandbox.private_cargo_home().resolve()
    writes = [ln for ln in prof.splitlines() if ln.startswith("(allow file-write*")]
    assert not any(f'(subpath "{home}")' in ln for ln in writes)
    for name in (".package-cache", ".package-cache-mutate", ".global-cache"):
        assert f'(allow file-write* (literal "{home}/{name}"))' in writes
    assert f'(allow file-read-data (subpath "{home}"))' in prof.splitlines()


@needs_cargo
@needs_sandbox
def test_a_second_sandboxed_build_reuses_the_first_ones_dependencies(tmp_path, monkeypatch):
    """The private home has the same path every run; a fresh one per run rebuilt every dependency."""
    import time

    monkeypatch.delenv(check.NO_DEFAULT_DEPS_ENV, raising=False)
    rust = "use serde::Serialize;\n#[derive(Serialize)] pub struct P { pub a: i64 }\n"
    kw = {"sandbox": True, "offline": True, "target_dir": str(tmp_path / "t")}
    assert _compile(rust, **kw)["status"] == "ok"
    started = time.monotonic()
    assert _compile(rust, **kw)["status"] == "ok"
    assert time.monotonic() - started < 5, "dependencies were recompiled"


def test_sandboxed_and_plain_runs_use_different_default_target_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.delenv(check.TARGET_DIR_ENV, raising=False)
    plain, boxed = check._cache_dir({"a": 1}), check._cache_dir({"a": 1}, sandboxed=True)
    assert plain != boxed and boxed.name == plain.name + "-sandbox"
    monkeypatch.setenv(check.TARGET_DIR_ENV, str(tmp_path / "mine"))
    assert check._cache_dir() == tmp_path / "mine"
    assert check._cache_dir(sandboxed=True) == tmp_path / "mine-sandbox"


def test_bwrap_arguments_confine_session_environment_and_binds(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "s3cret")
    env = sandbox.scrubbed_env(tmp_path / ".tmp", tmp_path / ".cargo-home")
    args = sandbox._bwrap_args(tmp_path, [tmp_path / "dep"], [tmp_path / "target"], env)
    assert {"--new-session", "--unshare-net", "--clearenv", "--die-with-parent"} <= set(args)
    setenv = [args[i + 1 : i + 3] for i, a in enumerate(args) if a == "--setenv"]
    assert ["PATH", "/usr/bin"] in setenv and [
        "CARGO_HOME",
        str(tmp_path / ".cargo-home"),
    ] in setenv
    assert "s3cret" not in " ".join(args)
    ro = [args[i + 1] for i, a in enumerate(args) if a == "--ro-bind-try"]
    home = sandbox.cargo_home()
    assert str(home / "registry") in ro and str(home) not in ro
    assert "/etc" not in ro and "/home" not in ro and str(Path.home()) not in ro
    assert str(tmp_path / "dep") in ro
    binds = [args[i + 1] for i, a in enumerate(args) if a == "--bind"]
    assert binds[:2] == [str(tmp_path), str(tmp_path / "target")]
    assert args[-6:-2] == ["--remount-ro", "/tmp", "--remount-ro", "/"]
    assert sorted(Path(b).name for b in binds[2:]) == [
        ".global-cache",
        ".package-cache",
        ".package-cache-mutate",
    ]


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
    assert argv[:2] == ["/usr/bin/env", "-i"]
    if sys.platform == "darwin":
        assert "PATH=/usr/bin:/bin" in argv
    else:
        env = [argv[i + 1 : i + 3] for i, arg in enumerate(argv) if arg == "--setenv"]
        assert ["PATH", "/usr/bin:/bin"] in env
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
