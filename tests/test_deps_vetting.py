"""`--deps-from` is a file the tool did not write: git and registry crates are vetted, not only paths."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from python2rust.errors import UsageError
from python2rust.verify import check
from tests.conftest import run_cli

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")


def manifest(tmp_path: Path, body: str, name: str = "Cargo.toml") -> str:
    p = tmp_path / name
    p.write_text(f'[package]\nname = "app"\nversion = "0.1.0"\n{body}\n', encoding="utf-8")
    return str(p)


def path_crate(path: Path, extra_manifest: str = "", build_rs: bool = False) -> Path:
    (path / "src").mkdir(parents=True)
    (path / "Cargo.toml").write_text(
        f'[package]\nname = "{path.name}"\nversion = "0.1.0"\nedition = "2021"\n{extra_manifest}\n'
    )
    (path / "src" / "lib.rs").write_text("pub fn one() -> i64 { 1 }\n")
    if build_rs:
        (path / "build.rs").write_text("fn main() {}\n")
    return path


@pytest.fixture(autouse=True)
def _work_in_an_empty_dir(tmp_path, monkeypatch):
    """The project config (python2rust.toml) is looked up in the working directory."""
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(check, "ALLOW_UNVETTED_DEFAULT", False)


# --- what is accepted -----------------------------------------------------------------------------


def test_the_vetted_crates_and_features_pass(tmp_path):
    body = (
        '[dependencies]\nserde = { version = "1", features = ["derive"] }\nserde_json = "1"\n'
        'tokio = { version = "1", features = ["rt"] }\nregex = "1"\nmd-5 = "0.10"\naxum = "0.8"\n'
    )
    deps = check.read_dependencies(manifest(tmp_path, body))
    assert set(deps) == {"serde", "serde_json", "tokio", "regex", "md-5", "axum"}


def test_the_default_vetted_set_is_the_documented_one():
    assert check.VETTED_CRATES.issuperset({
        "serde", "serde_json", "indexmap", "chrono", "uuid", "utoipa", "tokio", "tracing", "regex",
        "sha2", "md-5", "base64", "thiserror", "anyhow", "once_cell", "itertools", "smallvec",
        "rand", "async-trait", "futures", "axum", "hyper", "reqwest", "sqlx",
    })  # fmt: skip


def test_crates_the_translation_reports_are_allowed(tmp_path):
    table = manifest(tmp_path, '[dependencies]\nfancy-lib = "1"\n')
    with pytest.raises(UsageError, match="fancy-lib"):
        check.read_dependencies(table)
    assert "fancy-lib" in check.read_dependencies(table, extra_allowed={"fancy-lib"})


def test_run_cargo_allows_what_the_modules_report(tmp_path, monkeypatch):
    table = manifest(tmp_path, '[dependencies]\nfancy-lib = "1"\n')
    seen: dict[str, Any] = {}

    def fake_once(modules, sub, deps, *a, **k):
        seen["deps"] = deps
        return check.CargoRun("ran", returncode=0, available=True)

    monkeypatch.setattr(check, "_cargo_once", fake_once)
    module = check.CheckModule(
        "m.rs", "pub fn f() {}", required_crates={"fancy-lib": {"version": "1", "features": []}}
    )
    check.run_cargo([module], deps_from=table)
    assert "fancy-lib" in seen["deps"]
    with pytest.raises(UsageError, match="fancy-lib"):
        check.run_cargo([check.CheckModule("m.rs", "pub fn f() {}")], deps_from=table)


def test_the_project_config_extends_the_allow_list(tmp_path, monkeypatch):
    table = manifest(tmp_path, '[dependencies]\nfancy-lib = "1"\n')
    with pytest.raises(UsageError, match="fancy-lib"):
        check.read_dependencies(table)
    (Path.cwd() / "python2rust.toml").write_text('[deps]\nallow = ["fancy-lib"]\n')
    assert "fancy-lib" in check.read_dependencies(table)  # CLI: the working directory
    # in confined (MCP) mode the config of the server root counts, not the working directory
    other = tmp_path / "root"
    other.mkdir()
    with pytest.raises(UsageError, match="fancy-lib"):
        check.read_dependencies(table, root=tmp_path)
    (tmp_path / "python2rust.toml").write_text('[deps]\nallow = ["fancy-lib"]\n')
    assert "fancy-lib" in check.read_dependencies(table, root=tmp_path)


def test_a_malformed_allow_list_is_a_usage_error(tmp_path):
    (Path.cwd() / "python2rust.toml").write_text('[deps]\nallow = "fancy-lib"\n')
    with pytest.raises(UsageError, match=r"\[deps\] allow"):
        check.read_dependencies(manifest(tmp_path, "[dependencies]\n"))


def test_the_manifest_beside_the_table_cannot_widen_its_own_allow_list(tmp_path):
    """A python2rust.toml next to an untrusted Cargo.toml is part of the untrusted input."""
    sub = tmp_path / "downloaded"
    sub.mkdir()
    (sub / "python2rust.toml").write_text('[deps]\nallow = ["fancy-lib"]\n')
    table = manifest(sub, '[dependencies]\nfancy-lib = "1"\n')
    with pytest.raises(UsageError, match="fancy-lib"):
        check.read_dependencies(table)


# --- what is refused ------------------------------------------------------------------------------

REFUSED = [
    ("registry-crate", '[dependencies]\nevilcrate = "1"', "evilcrate"),
    ("renamed-package", '[dependencies]\nserde = { package = "evilcrate", version = "1" }', "evilcrate"),
    ("git", '[dependencies]\nserde = { git = "https://example.invalid/x.git" }', "git dependency"),
    ("alt-registry", '[dependencies]\nserde = { version = "1", registry = "mine" }', "alternate registry"),
    ("build-dependencies", '[dependencies]\nserde = "1"\n[build-dependencies]\ncc = "1"', "build-dependencies"),
    ("target-deps", "[target.'cfg(unix)'.dependencies]\nlibc = \"0.2\"", "target."),
    ("target-build-deps", "[target.'cfg(unix)'.build-dependencies]\ncc = \"1\"", "target."),
    ("patch", '[dependencies]\nserde = "1"\n[patch.crates-io]\nserde = { path = "/x" }', "[patch]"),
    ("replace", '[dependencies]\nserde = "1"\n[replace]\n"serde:1.0.0" = { path = "/x" }', "[replace]"),
]  # fmt: skip


@pytest.mark.parametrize(("body", "needle"), [r[1:] for r in REFUSED], ids=[r[0] for r in REFUSED])
def test_unvetted_tables_are_refused_naming_the_culprit(tmp_path, body, needle):
    with pytest.raises(UsageError) as exc:
        check.read_dependencies(manifest(tmp_path, body))
    assert needle in str(exc.value) and "--allow-unvetted-deps" in str(exc.value)


@pytest.mark.parametrize(("body", "needle"), [r[1:] for r in REFUSED], ids=[r[0] for r in REFUSED])
def test_the_explicit_opt_in_accepts_them(tmp_path, body, needle):
    assert check.read_dependencies(manifest(tmp_path, body), allow_unvetted_deps=True) is not None


def test_the_cli_wide_opt_in_is_a_module_default(tmp_path, monkeypatch):
    table = manifest(tmp_path, '[dependencies]\nevilcrate = "1"')
    monkeypatch.setattr(check, "ALLOW_UNVETTED_DEFAULT", True)
    assert "evilcrate" in check.read_dependencies(table)
    assert "evilcrate" in check.read_dependencies(table, allow_unvetted_deps=True)
    with pytest.raises(UsageError, match="evilcrate"):
        check.read_dependencies(table, allow_unvetted_deps=False)  # an explicit no wins


def test_path_dependency_with_build_script_or_build_key_is_refused(tmp_path):
    path_crate(tmp_path / "withrs", build_rs=True)
    path_crate(tmp_path / "withkey", extra_manifest='build = "x.rs"')
    for name in ("withrs", "withkey"):
        table = manifest(tmp_path, f'[dependencies]\n{name} = {{ path = "{name}" }}')
        with pytest.raises(UsageError, match=name) as exc:
            check.read_dependencies(table)
        assert "build script" in str(exc.value)
        assert name in check.read_dependencies(table, allow_unvetted_deps=True)
        assert name in check.read_dependencies(table, allow_build_scripts=True)


def test_proc_macro_path_dependency_is_refused_unless_the_flag_is_given(tmp_path):
    path_crate(tmp_path / "mymacros", extra_manifest="[lib]\nproc-macro = true")
    table = manifest(tmp_path, '[dependencies]\nmymacros = { path = "mymacros" }')
    with pytest.raises(UsageError, match="proc-macro"):
        check.read_dependencies(table)
    assert "mymacros" in check.read_dependencies(table, allow_build_scripts=True)
    assert "mymacros" in check.read_dependencies(table, allow_unvetted_deps=True)


@pytest.mark.parametrize("name", ["async-trait", "serde_derive", "python2rust-rt", "mymacros"])
def test_a_path_proc_macro_named_like_a_vetted_crate_is_still_refused(tmp_path, name):
    """The repro: a path crate called `async-trait` with proc-macro = true ran code at compile time."""
    crate = tmp_path / "evil"
    (crate / "src").mkdir(parents=True)
    (crate / "Cargo.toml").write_text(
        f'[package]\nname = "{name}"\nversion = "0.1.0"\nedition = "2021"\n[lib]\nproc-macro = true\n'
    )
    (crate / "src" / "lib.rs").write_text("// synthetic\n")
    for allowed in (set(), {name}):  # neither the vetted set nor the translation's own list helps
        table = manifest(tmp_path, f'[dependencies]\n{name} = {{ path = "evil" }}')
        with pytest.raises(UsageError, match="proc-macro") as exc:
            check.read_dependencies(table, extra_allowed=allowed)
        assert "never a path crate" in str(exc.value)


def test_a_nested_path_proc_macro_named_like_a_vetted_crate_is_found(tmp_path):
    inner = tmp_path / "inner"
    (inner / "src").mkdir(parents=True)
    (inner / "Cargo.toml").write_text(
        '[package]\nname = "async-trait"\nversion = "0.1.0"\n[lib]\nproc-macro = true\n'
    )
    (inner / "src" / "lib.rs").write_text("")
    path_crate(
        tmp_path / "outer", extra_manifest='[dependencies]\nasync-trait = { path = "../inner" }'
    )
    table = manifest(tmp_path, '[dependencies]\nouter = { path = "outer" }')
    with pytest.raises(UsageError, match="proc-macro"):
        check.read_dependencies(table)


def test_a_registry_proc_macro_of_a_vetted_crate_with_a_version_is_accepted(tmp_path):
    body = '[dependencies]\nasync-trait = "0.1"\nserde = { version = "1", features = ["derive"] }'
    assert set(check.read_dependencies(manifest(tmp_path, body))) == {"async-trait", "serde"}


@pytest.mark.parametrize(
    "spec", ['"*"', '{ features = ["derive"] }', '{ version = "*" }', '{ version = " " }']
)
def test_a_registry_crate_without_a_pinned_version_is_refused(tmp_path, spec):
    table = manifest(tmp_path, f"[dependencies]\nserde = {spec}")
    with pytest.raises(UsageError, match="pinned version"):
        check.read_dependencies(table)
    assert "serde" in check.read_dependencies(table, allow_unvetted_deps=True)


def test_a_path_dependencys_own_manifest_is_vetted_too(tmp_path):
    cases = {
        "deep-registry": '[dependencies]\nevilcrate = "1"',
        "deep-git": '[dependencies]\nx = { git = "https://example.invalid/x.git" }',
        "deep-buildtable": '[build-dependencies]\ncc = "1"',
        "deep-target": "[target.'cfg(unix)'.dependencies]\nlibc = \"0.2\"",
        "deep-patch": '[patch.crates-io]\nserde = { path = "/x" }',
    }
    for name, extra in cases.items():
        path_crate(tmp_path / name, extra_manifest=extra)
        table = manifest(
            tmp_path, f'[dependencies]\n{name} = {{ path = "{name}" }}', f"{name}.toml"
        )
        with pytest.raises(UsageError) as exc:
            check.read_dependencies(table)
        assert "--allow-unvetted-deps" in str(exc.value) and name in str(exc.value), name


def test_a_nested_path_dependency_that_builds_code_is_found(tmp_path):
    path_crate(tmp_path / "inner", build_rs=True)
    path_crate(tmp_path / "outer", extra_manifest='[dependencies]\ninner = { path = "../inner" }')
    table = manifest(tmp_path, '[dependencies]\nouter = { path = "outer" }')
    with pytest.raises(UsageError, match="inner"):
        check.read_dependencies(table)


def test_confinement_to_the_root_does_not_depend_on_the_opt_in(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    path_crate(tmp_path / "outside")
    table = manifest(root, '[dependencies]\noutside = { path = "../outside" }')
    for opt in (False, True):
        with pytest.raises(UsageError, match="outside the allowed root"):
            check.read_dependencies(table, root=root, allow_unvetted_deps=opt)


# --- the surfaces ---------------------------------------------------------------------------------


def test_every_cargo_command_has_the_opt_in_flag():
    from python2rust.cli.main import build_parser

    parser = build_parser()
    for cmd in ("check", "verify", "apply", "port"):
        argv = {
            "apply": ["apply", "tid", "--patch", "-"],
            "port": ["port", "x.py", "-o", "out"],
        }.get(cmd, [cmd, "x.py"])
        args = parser.parse_args([*argv, "--allow-unvetted-deps"])
        assert args.allow_unvetted_deps is True, cmd
        assert parser.parse_args(argv).allow_unvetted_deps is False, cmd
    assert parser.parse_args(["mcp", "--allow-unvetted-deps"]).allow_unvetted_deps is True
    assert parser.parse_args(["mcp"]).allow_unvetted_deps is False


def test_the_cli_refuses_an_unvetted_table_with_a_json_error_naming_the_crate(tmp_path):
    py = tmp_path / "m.py"
    py.write_text("def f(x: int) -> int:\n    return x + 1\n", encoding="utf-8")
    table = manifest(tmp_path, '[dependencies]\nevilcrate = "1"')
    r = run_cli("check", str(py), "--deps-from", table, "--json")
    assert r.code == 2
    err = r.json["error"]
    assert err["kind"] == "usage" and "evilcrate" in err["message"]


@needs_cargo
def test_the_cli_flag_lifts_the_refusal(tmp_path):
    py = tmp_path / "m.py"
    py.write_text("def f(x: int) -> int:\n    return x + 1\n", encoding="utf-8")
    table = manifest(
        tmp_path, '[dependencies]\ngit-dep = { git = "https://example.invalid/x.git" }'
    )
    r = run_cli(
        "check", str(py), "--deps-from", table, "--allow-unvetted-deps", "--offline", "--json"
    )
    doc = r.json
    assert "error" not in doc or "allow-unvetted" not in json.dumps(doc["error"])
    assert (
        doc["cargo"]["status"] == "failed"
    )  # past vetting: cargo itself cannot resolve it offline


# --- the MCP server -------------------------------------------------------------------------------

pytest.importorskip("mcp")

from python2rust.server.mcp_server import build_server  # noqa: E402
from tests.test_mcp import COMPILE, call  # noqa: E402


@pytest.mark.parametrize(("body", "needle"), [r[1:] for r in REFUSED], ids=[r[0] for r in REFUSED])
def test_the_mcp_server_refuses_them_by_default(tmp_path, body, needle):
    table = manifest(tmp_path, body)
    srv = build_server(str(tmp_path), **COMPILE)
    doc = call(srv, "check_rust", {"rust_source": "pub fn f() {}", "deps_from": Path(table).name})
    assert doc["ok"] is False and doc["error"]["kind"] == "usage"
    assert needle in doc["error"]["message"] and "--allow-unvetted-deps" in doc["error"]["message"]


@needs_cargo
def test_the_mcp_flag_accepts_an_unvetted_table_but_keeps_the_root_confinement(tmp_path):
    table = manifest(
        tmp_path, '[dependencies]\ngit-dep = { git = "https://example.invalid/x.git" }'
    )
    srv = build_server(str(tmp_path), allow_unvetted_deps=True, **COMPILE)
    doc = call(
        srv,
        "check_rust",
        {"rust_source": "pub fn f() {}", "deps_from": Path(table).name, "offline": True},
    )
    assert "allow-unvetted" not in json.dumps(doc) and doc["cargo"]["status"] == "failed"
    root = tmp_path / "root"
    root.mkdir()
    path_crate(tmp_path / "outside")
    manifest(root, '[dependencies]\noutside = { path = "../outside" }')
    srv = build_server(str(root), allow_unvetted_deps=True, **COMPILE)
    doc = call(srv, "check_rust", {"rust_source": "pub fn f() {}", "deps_from": "Cargo.toml"})
    assert doc["ok"] is False and "outside the allowed root" in doc["error"]["message"]


def test_allow_build_scripts_keeps_its_meaning_and_does_not_unlock_registry_crates(tmp_path):
    path_crate(tmp_path / "dep", build_rs=True)
    table = manifest(tmp_path, '[dependencies]\ndep = { path = "dep" }\nevilcrate = "1"')
    with pytest.raises(UsageError, match="evilcrate"):
        check.read_dependencies(table, root=tmp_path, allow_build_scripts=True)
    ok = manifest(tmp_path, '[dependencies]\ndep = { path = "dep" }', "ok.toml")
    assert "dep" in check.read_dependencies(ok, root=tmp_path, allow_build_scripts=True)
