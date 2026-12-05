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
    # no source map: the heuristic runs and says so
    assert (
        mismatch["file"] == "m.py"
        and mismatch["python_line"] == 5
        and mismatch["mapped_by"] == "approximate"
    )


@needs_cargo
def test_error_inside_a_todo_maps_to_the_todo(target_dir):
    rust = "pub fn f() -> i64 {\n    let x: String = 1;\n    x\n}\n"
    todo = {"id": "T1", "rust_line": 2, "line": 7}
    res = check.run_check(
        [check.CheckModule("m.py", rust, [todo], "def f(): ...\n")], target_dir=target_dir
    )
    first = res["diagnostics"][0]
    assert first["mapped_by"] == "approximate" and first["python_line"] == 7
    assert first["todo_id"] == "T1"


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


@needs_cargo
def test_source_map_maps_errors_exactly(target_dir):
    rust = (
        "pub fn a() -> i64 {\n    1\n}\n\npub fn b() -> i64 {\n    let x: String = 1;\n    2\n}\n"
    )
    smap = [
        {"rust_line": 1, "py_file": "m.py", "py_line": 3, "py_end_line": 4, "item": "a"},
        {"rust_line": 5, "py_file": "m.py", "py_line": 10, "py_end_line": 14, "item": "b"},
        {"rust_line": 6, "py_file": "m.py", "py_line": 12, "py_end_line": 12, "item": "b"},
        {"rust_line": 7, "py_file": "m.py", "py_line": 13, "py_end_line": 13, "item": "b"},
    ]
    res = check.run_check(
        [check.CheckModule("m.py", rust, [], "x = 1\n", smap)], target_dir=target_dir
    )
    err = res["diagnostics"][0]
    assert (err["mapped_by"], err["python_line"], err["item"]) == ("source_map", 12, "b")


def test_map_line_picks_the_preceding_entry():
    smap = [{"rust_line": 3, "py_line": 1}, {"rust_line": 8, "py_line": 5}]
    assert check.map_line(smap, 2) is None
    assert check.map_line(smap, 3) == smap[0]
    assert check.map_line(smap, 7) == smap[0]
    assert check.map_line(smap, 9) == smap[1]
