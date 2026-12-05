"""`check` against a real cargo (skipped when cargo is missing) plus the cargo-missing path."""

from __future__ import annotations

import shutil
import subprocess
import sys

import pytest

from python2rust import check

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")


@pytest.fixture(scope="module")
def target_dir(tmp_path_factory):
    return str(tmp_path_factory.mktemp("target"))


@needs_cargo
def test_clean_rust_is_ok(target_dir):
    res = check.run_check(
        [check.CheckModule("a.rs", "pub fn f() -> i64 { 1 }\n")], target_dir=target_dir
    )
    assert res["status"] == "ok" and res["errors"] == 0


@needs_cargo
def test_errors_are_categorised_and_mapped_to_python(target_dir):
    rust = (
        "pub fn good() -> i64 {\n    1\n}\n"
        "\n"
        "pub fn bad(a: i64) -> String {\n    a\n}\n"
        "\n"
        "pub fn lazy() -> i64 {\n    todo!()\n}\n"
        "use missing_crate::Thing;\n"
    )
    python = "def good():\n    return 1\n\n\ndef bad(a):\n    return a\n"
    mod = check.CheckModule("m.py", rust, [], python)
    res = check.run_check([mod], target_dir=target_dir, offline=True)
    assert res["status"] == "errors"
    cats = res["errors_by_category"]
    assert cats["type-mismatch"] == 1 and cats["unresolved-import"] == 1
    mismatch = next(e for e in res["diagnostics"] if e["category"] == "type-mismatch")
    assert (
        mismatch["file"] == "m.py"
        and mismatch["python_line"] == 5
        and mismatch["mapped_by"] == "item"
    )


@needs_cargo
def test_error_inside_a_todo_maps_to_the_todo(target_dir):
    rust = "pub fn f() -> i64 {\n    let x: String = 1;\n    x\n}\n"
    todo = {"id": "T1", "rust_line": 2, "line": 7}
    res = check.run_check(
        [check.CheckModule("m.py", rust, [todo], "def f(): ...\n")], target_dir=target_dir
    )
    first = res["diagnostics"][0]
    assert first["mapped_by"] == "todo" and first["python_line"] == 7 and first["todo_id"] == "T1"


@needs_cargo
def test_syntax_error_category(target_dir):
    res = check.run_check([check.CheckModule("a.rs", "pub fn (\n")], target_dir=target_dir)
    assert res["errors_by_category"] == {"syntax": 1}


@needs_cargo
def test_deps_from_workspace_table_with_path_made_absolute(tmp_path, target_dir):
    local = tmp_path / "libs" / "tiny"
    (local / "src").mkdir(parents=True)
    (local / "Cargo.toml").write_text(
        '[package]\nname = "tiny"\nversion = "0.1.0"\nedition = "2021"\n'
    )
    (local / "src" / "lib.rs").write_text("pub fn one() -> i64 { 1 }\n")
    (tmp_path / "proj").mkdir()
    manifest = tmp_path / "proj" / "Cargo.toml"
    manifest.write_text(
        '[package]\nname = "app"\nversion = "0.1.0"\nedition = "2021"\n[workspace]\n[workspace.dependencies]\ntiny = { path = "../libs/tiny" }\n[dependencies]\ntiny = { workspace = true }\n'
    )
    deps = check.read_dependencies(str(manifest))
    assert deps["tiny"]["path"] == str(local.resolve())
    rust = "pub fn f() -> i64 { tiny::one() }\n"
    res = check.run_check(
        [check.CheckModule("a.rs", rust)],
        deps_from=str(manifest),
        offline=True,
        target_dir=target_dir,
    )
    assert res["status"] == "ok", res


def test_missing_cargo_is_reported_not_hidden(monkeypatch):
    monkeypatch.setattr(check.shutil, "which", lambda name: None)
    res = check.run_check([check.CheckModule("a.rs", "fn f() {}")])
    assert res["status"] == "skipped" and res["available"] is False and "cargo" in res["reason"]


def test_missing_cargo_via_cli_exits_1_with_skipped(tmp_path):
    f = tmp_path / "a.rs"
    f.write_text("pub fn f() {}\n")
    empty = tmp_path / "empty"
    empty.mkdir()
    p = subprocess.run(
        [sys.executable, "-m", "python2rust", "check", str(f), "--json"],
        capture_output=True,
        text=True,
        env={"PATH": str(empty), "HOME": str(tmp_path)},
    )
    import json

    doc = json.loads(p.stdout)
    assert p.returncode == 1 and doc["cargo"]["status"] == "skipped" and doc["ok"] is False


def test_deps_from_errors_are_usage_errors(tmp_path):
    with pytest.raises(Exception, match="does not exist"):
        check.read_dependencies(str(tmp_path / "nope.toml"))
