"""CLI compiles (check, verify, apply, port, done) run in the OS sandbox, or refuse / warn loudly."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from python2rust.cli.main import main
from python2rust.errors import UsageError
from python2rust.verify import check, sandbox

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")
needs_sandbox = pytest.mark.skipif(sandbox.find() is None, reason="no compile sandbox tool")

SECRET = "TOP-SECRET-LINE-cli-52e0"


@pytest.fixture(autouse=True)
def _fresh_policy(monkeypatch: pytest.MonkeyPatch):
    sandbox.reset_cli()
    monkeypatch.delenv(sandbox.UNSANDBOXED_ENV, raising=False)
    monkeypatch.setenv(check.NO_DEFAULT_DEPS_ENV, "1")
    yield
    sandbox.reset_cli()


def _leak(path: Path) -> str:
    return (
        f'pub const S: &str = include_str!("{path}");\n'
        'const _: () = assert!(S.is_empty(), "{}", S);\n'
        "pub fn f() -> i64 { 1 }\n"
    )


def _secret(tmp_path: Path) -> Path:
    p = tmp_path / "outside" / "secret.txt"
    p.parent.mkdir()
    p.write_text(SECRET, encoding="utf-8")
    return p


# --- the policy -----------------------------------------------------------------------------------


def test_nothing_is_demanded_until_the_cli_configures_it() -> None:
    assert sandbox.resolve() is False


def test_a_configured_cli_with_a_tool_sandboxes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox, "find", lambda: "/usr/bin/sandbox-exec")
    sandbox.configure_cli(False)
    assert sandbox.resolve() is True


def test_without_a_tool_the_cli_refuses_and_names_the_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox, "find", lambda: None)
    sandbox.configure_cli(False)
    with pytest.raises(UsageError, match="--allow-unsandboxed-compile") as exc:
        sandbox.resolve()
    assert "no compile sandbox" in str(exc.value)


@pytest.mark.parametrize("how", ["flag", "env"])
def test_the_opt_out_warns_loudly_once_and_compiles_unconfined(
    how: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sandbox, "find", lambda: None)
    if how == "env":
        monkeypatch.setenv(sandbox.UNSANDBOXED_ENV, "1")
    sandbox.configure_cli(how == "flag")
    assert sandbox.resolve() is False
    assert sandbox.resolve() is False
    err = capsys.readouterr().err
    assert err.count("WARNING: compiling WITHOUT an OS sandbox") == 1


def test_an_explicit_demand_still_refuses_even_with_the_opt_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sandbox, "find", lambda: None)
    sandbox.configure_cli(True)
    with pytest.raises(UsageError, match="no compile sandbox"):
        sandbox.resolve(True)  # the MCP server's rule: no silent fallback for model-submitted Rust


# --- compiles through the single switch -------------------------------------------------------------


@needs_cargo
@needs_sandbox
def test_run_check_is_sandboxed_once_the_cli_is_configured(tmp_path: Path) -> None:
    rust = _leak(_secret(tmp_path))
    mods = [check.CheckModule("<rust>", rust)]
    assert SECRET in json.dumps(check.run_check(mods)), "the control must leak"
    sandbox.configure_cli(False)
    boxed = check.run_check(mods)
    assert boxed["status"] == "errors" and SECRET not in json.dumps(boxed)


def _crate(root: Path, rust: str) -> Path:
    (root / "src").mkdir(parents=True)
    (root / "Cargo.toml").write_text(
        '[package]\nname = "boxed"\nversion = "0.1.0"\nedition = "2021"\n', encoding="utf-8"
    )
    (root / "src" / "lib.rs").write_text(rust, encoding="utf-8")
    return root


@needs_cargo
@needs_sandbox
def test_run_in_crate_is_sandboxed_once_the_cli_is_configured(tmp_path: Path) -> None:
    crate = _crate(tmp_path / "leaky", _leak(_secret(tmp_path)))
    run = check.run_in_crate(crate, target_dir=str(tmp_path / "t1"))
    assert SECRET in json.dumps(run.messages), "the control must leak"
    sandbox.configure_cli(False)
    boxed = check.run_in_crate(crate, target_dir=str(tmp_path / "t2"))
    assert boxed.status == "ran" and boxed.returncode != 0
    assert SECRET not in json.dumps(boxed.messages) and SECRET not in boxed.stderr


@needs_cargo
@needs_sandbox
def test_run_in_crate_still_compiles_a_normal_crate_and_writes_only_the_target_dir(
    tmp_path: Path,
) -> None:
    crate = _crate(tmp_path / "ok", "pub fn f(x: i64) -> i64 { x + 1 }\n")
    sandbox.configure_cli(False)
    run = check.run_in_crate(crate)
    assert run.status == "ran" and run.returncode == 0, run.stderr
    assert (crate / "target").is_dir()
    assert sorted(p.name for p in crate.iterdir()) == ["Cargo.lock", "Cargo.toml", "src", "target"]


@needs_cargo
@needs_sandbox
def test_run_in_crate_reads_a_path_dependency_of_the_crate(tmp_path: Path) -> None:
    dep = tmp_path / "dep"
    (dep / "src").mkdir(parents=True)
    (dep / "Cargo.toml").write_text(
        '[package]\nname = "dep"\nversion = "0.1.0"\nedition = "2021"\n'
    )
    (dep / "src" / "lib.rs").write_text("pub fn one() -> i64 { 1 }\n")
    crate = tmp_path / "app"
    (crate / "src").mkdir(parents=True)
    (crate / "Cargo.toml").write_text(
        '[package]\nname = "app"\nversion = "0.1.0"\nedition = "2021"\n'
        '[dependencies]\ndep = { path = "../dep" }\n'
    )
    (crate / "src" / "lib.rs").write_text("pub fn f() -> i64 { dep::one() }\n")
    sandbox.configure_cli(False)
    run = check.run_in_crate(crate, target_dir=str(tmp_path / "t"))
    assert run.returncode == 0, run.stderr


# --- the command line -----------------------------------------------------------------------------


def _py(tmp_path: Path) -> Path:
    p = tmp_path / "m.py"
    p.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    return p


@pytest.mark.parametrize("command", ["check", "verify", "apply", "port", "done", "coverage"])
def test_every_compiling_command_takes_the_flag(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        main([command, "--help"])
    assert exc.value.code == 0
    assert "--allow-unsandboxed-compile" in capsys.readouterr().out


@needs_cargo
def test_check_without_a_sandbox_tool_exits_2_naming_the_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sandbox, "find", lambda: None)
    code = main(
        ["check", str(_py(tmp_path)), "--json", "--quiet", "--target-dir", str(tmp_path / "t")]
    )
    assert code == 2
    doc: dict[str, Any] = json.loads(capsys.readouterr().out)
    assert (
        doc["error"]["kind"] == "usage" and "--allow-unsandboxed-compile" in doc["error"]["message"]
    )


@needs_cargo
def test_check_with_the_flag_warns_and_compiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sandbox, "find", lambda: None)
    code = main(
        ["check", str(_py(tmp_path)), "--json", "--quiet", "--allow-unsandboxed-compile",
         "--target-dir", str(tmp_path / "t")]
    )  # fmt: skip
    captured = capsys.readouterr()
    assert code == 0, captured
    assert "WITHOUT an OS sandbox" in captured.err
    assert json.loads(captured.out)["cargo"]["status"] == "ok"


@needs_cargo
@needs_sandbox
def test_check_sandboxes_by_default_when_a_tool_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[list[str]] = []
    real = sandbox.wrap

    def spy(argv: list[str], *a: Any, **k: Any) -> list[str]:
        seen.append(argv)
        return real(argv, *a, **k)

    monkeypatch.setattr(sandbox, "wrap", spy)
    code = main(
        ["check", str(_py(tmp_path)), "--json", "--quiet", "--target-dir", str(tmp_path / "t")]
    )
    assert code == 0, capsys.readouterr()
    assert seen and seen[0][1] == "check"


# --- a tool that is installed but cannot confine does not count ------------------------------------


@pytest.fixture
def fake_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    sandbox._works.cache_clear()

    def make(exit_code: int) -> Path:
        tool = tmp_path / "fake-sandbox"
        tool.write_text(f"#!/bin/sh\nexit {exit_code}\n", encoding="utf-8")
        tool.chmod(0o755)
        monkeypatch.setattr(
            shutil,
            "which",
            lambda name, *a, **k: str(tool) if name in ("sandbox-exec", "bwrap") else None,
        )
        return tool

    yield make
    sandbox._works.cache_clear()


@pytest.mark.skipif(sys.platform not in ("darwin", "linux"), reason="no sandbox tool on this OS")
def test_a_tool_that_works_is_found(fake_tool) -> None:
    tool = fake_tool(0)
    assert sandbox.find() == str(tool)


@pytest.mark.skipif(sys.platform not in ("darwin", "linux"), reason="no sandbox tool on this OS")
def test_a_tool_that_exits_non_zero_is_not_a_sandbox(fake_tool) -> None:
    """bwrap without user namespaces, or sandbox-exec inside another sandbox: the probe fails."""
    fake_tool(1)
    assert sandbox.find() is None
    sandbox.configure_cli(False)
    with pytest.raises(UsageError, match="--allow-unsandboxed-compile"):
        sandbox.resolve()


def test_the_probe_runs_once_per_tool(fake_tool) -> None:
    if sys.platform not in ("darwin", "linux"):
        pytest.skip("no sandbox tool on this OS")
    fake_tool(0)
    sandbox.find()
    sandbox.find()
    assert sandbox._works.cache_info().misses == 1


# --- the MCP tests fail, not fall back, without a sandbox ---------------------------------------


def _pytest_mcp_guard(
    tmp_path: Path, extra_env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    empty = tmp_path / "empty-path"
    empty.mkdir(exist_ok=True)
    env = {"PATH": str(empty), "HOME": str(tmp_path), **extra_env}  # no sandbox tool on PATH
    node = "tests/test_mcp.py::test_the_machine_has_a_compile_sandbox_or_the_run_says_it_is_unsandboxed"
    return subprocess.run(
        [sys.executable, "-m", "pytest", node, "-q", "-p", "no:cacheprovider"],
        cwd=Path(__file__).parent.parent, env=env, capture_output=True, text=True, timeout=120,
    )  # fmt: skip


def test_test_mcp_fails_on_a_machine_without_a_sandbox_tool(tmp_path: Path) -> None:
    run = _pytest_mcp_guard(tmp_path, {})
    assert run.returncode == 1, run.stdout
    assert "PYTHON2RUST_TESTS_ALLOW_UNSANDBOXED=1" in run.stdout


def test_test_mcp_runs_unsandboxed_only_when_the_run_says_so(tmp_path: Path) -> None:
    run = _pytest_mcp_guard(tmp_path, {"PYTHON2RUST_TESTS_ALLOW_UNSANDBOXED": "1"})
    assert run.returncode == 0, run.stdout
