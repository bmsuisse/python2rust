"""Directories are translated as a project: imports between modules resolve, and the crate tree
(lib.rs, mod.rs, nested modules) is what `check`, `verify`, `port` and `translate -o` work on."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

from python2rust.verify import check
from tests.conftest import run_cli

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")
SHOP = Path(__file__).parent / "data" / "projects" / "shop"
TREE = {
    "app/__init__.py": "",
    "app/pricing.py": "def total(a: int, b: int) -> int:\n    return a + b\n",
    "app/report.py": (
        "from app.pricing import total\n\n\ndef label(a: int, b: int) -> str:\n"
        "    return str(total(a, b))\n"
    ),
}


@pytest.fixture
def tree(tmp_path):
    for rel, text in TREE.items():
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    return tmp_path


def by_file(doc):
    return {f["file"].rsplit("/", 1)[-1]: f for f in doc["files"]}


def test_a_directory_is_translated_as_a_project_and_imports_resolve(cli, schema_check, tree):
    r = cli("translate", str(tree), "--json")
    doc = r.json
    schema_check("translate", doc)
    files = by_file(doc)
    report = files["report.py"]
    assert report["module"]["rust_module"].endswith("app::report")
    assert report["module"]["crate_path"] == "app/report.rs"
    assert report["module"]["depends_on"] == ["app.pricing"]
    assert files["__init__.py"]["module"]["crate_path"] == "app/mod.rs"
    assert "use crate::app::pricing::total" in report["rust"]
    assert r.code == 0 and doc["summary"]["todo_count"] == 0


def test_per_file_mode_translates_every_file_alone(cli, tree):
    doc = cli("translate", str(tree), "--per-file", "--json").json
    report = by_file(doc)["report.py"]
    assert "module" not in report
    assert "use crate::app::pricing::total" not in report["rust"]  # the import cannot resolve alone


def test_reports_use_the_display_name_not_the_cores_relative_path(cli, tree):
    doc = cli("translate", str(tree), "--json").json
    report = by_file(doc)["report.py"]
    assert report["file"] == (tree / "app" / "report.py").as_posix()
    for key in ("diagnostics", "todos", "drift"):
        assert all(i["file"] == report["file"] for i in report[key])


def test_a_single_file_is_never_a_project(cli, tree):
    doc = cli("translate", str(tree / "app" / "report.py"), "--json").json
    assert "module" not in doc["files"][0]


def test_package_directory_given_directly_keeps_the_package_name(cli, tree):
    doc = cli("translate", str(tree / "app"), "--json").json  # the directory IS the package
    files = by_file(doc)
    assert files["report.py"]["module"]["name"] == "app.report"
    assert "use crate::app::pricing::total" in files["report.py"]["rust"]


def test_output_dir_is_a_crate_source_tree(cli, tree, tmp_path_factory):
    out = tmp_path_factory.mktemp("out")
    assert cli("translate", str(tree), "-o", str(out), "--json").code == 0
    assert (out / "lib.rs").read_text().count("pub mod app;") == 1
    mod = (out / "app" / "mod.rs").read_text()
    assert "pub mod pricing;" in mod and "pub mod report;" in mod
    assert (out / "app" / "report.rs").is_file() and (out / "app" / "report.rs.map").is_file()


def test_module_tree_declares_nested_packages_and_inline_directories():
    lib, footers = check.module_tree(
        ["a/mod.rs", "a/b.rs", "a/sub/mod.rs", "a/sub/c.rs", "loose/d.rs", "top.rs"]
    )
    assert "pub mod a;" in lib and "pub mod top;" in lib
    assert "pub mod loose {\n    pub mod d;\n}" in lib  # no mod.rs: an inline module
    assert footers["a/mod.rs"].split() == ["pub", "mod", "b;", "pub", "mod", "sub;"]
    assert footers["a/sub/mod.rs"].split() == ["pub", "mod", "c;"]
    assert check.rust_module_path("a/sub/mod.rs") == "a::sub"
    assert check.rust_module_path("a/b.rs") == "a::b"
    assert check.crate_module_name([check.CheckModule("x", "")], 0) == "m000"


def test_the_runtime_crate_keeps_its_path_and_the_union_of_features_across_modules(monkeypatch):
    monkeypatch.setattr(check, "runtime_crate_path", lambda: Path("/rt"))
    reg = {"version": "0.1", "features": []}
    mods = [
        check.CheckModule("a", "", required_crates={"python2rust-rt": reg}),
        check.CheckModule(
            "b",
            "",
            required_crates={"python2rust-rt": {"version": "0.1", "features": ["pydantic"]}},
        ),
        check.CheckModule("c", "", required_crates={"python2rust-rt": reg}),  # must not reset it
    ]
    assert check.with_required_crates({}, mods)["python2rust-rt"] == {
        "path": "/rt",
        "features": ["pydantic"],
    }


@needs_cargo
def test_check_and_verify_compile_the_project_tree(cli, schema_check, tree, target_dir):
    r = cli("verify", str(tree), "--level", "check", "--json", "--target-dir", target_dir)
    doc = r.json
    schema_check("verify", doc)
    names = {f["function"]: f for fl in doc["files"] for f in fl["functions"]}
    assert names["label"]["rungs"]["check"] == "pass"  # needs `use crate::app::pricing::total`
    assert names["total"]["check_clean"] and names["label"]["check_clean"]
    assert doc["summary"]["failing_functions"] == 0
    c = cli("check", str(tree), "--json", "--target-dir", target_dir)
    assert c.json["cargo"]["status"] == "ok" and c.code == 0


@needs_cargo
def test_the_shop_project_compiles_except_its_deliberately_broken_module(cli, target_dir):
    doc = cli("verify", str(SHOP), "--level", "check", "--json", "--target-dir", target_dir).json
    fns = [(fl["file"].rsplit("/", 1)[-1], f) for fl in doc["files"] for f in fl["functions"]]
    assert doc["summary"]["failing_functions"] == 0  # nothing fails to compile ...
    broken = [f for name, f in fns if name == "broken.py"]
    assert broken and all(f["has_todo"] for f in broken)  # ... the TODOs are the broken module's
    assert sum(f["check_clean"] for _, f in fns) >= 10


@needs_cargo
def test_port_works_on_a_project_and_writes_a_crate_tree(tree, tmp_path_factory):
    work = tmp_path_factory.mktemp("port")
    agent = work / "agent.py"
    agent.write_text(
        "import json, sys\njson.load(sys.stdin)\nprint(json.dumps({'replacement': '0'}))\n",
        encoding="utf-8",
    )
    crate = work / "crate"
    r = run_cli(
        "port", str(tree), "-o", str(crate), "--project", str(work), "--offline", "--json",
        "--agent", "cmd", "--agent-cmd", f"{sys.executable} {agent}",
    )  # fmt: skip
    doc = r.json
    assert r.code == 0 and doc["status"] == "converged", doc["review_queue"]
    assert (crate / "src" / "app" / "report.rs").is_file() and (crate / "src" / "lib.rs").is_file()
    again = run_cli(
        "port", str(tree), "-o", str(crate), "--project", str(work), "--offline", "--json",
    )  # fmt: skip
    assert again.json["cache"]["hits"] == 3 and again.json["cache"]["misses"] == 0
    (tree / "app" / "pricing.py").write_text(
        TREE["app/pricing.py"] + "\n# changed\n", encoding="utf-8"
    )
    third = run_cli(
        "port", str(tree), "-o", str(crate), "--project", str(work), "--offline", "--json"
    )
    assert (
        third.json["cache"]["misses"] == 3
    )  # a project's files depend on each other: all retranslate


def test_a_module_named_like_a_rust_keyword_is_declared_as_a_raw_identifier():
    lib, footers = check.module_tree(
        ["dyn.rs", "pkg/mod.rs", "pkg/match.rs", "type/mod.rs", "type/x.rs"]
    )
    assert "pub mod r#dyn;" in lib and "pub mod r#type;" in lib and "pub mod pkg;" in lib
    assert "pub mod r#match;" in footers["pkg/mod.rs"] and "pub mod x;" in footers["type/mod.rs"]
    assert check.rust_module_path("pkg/match.rs") == "pkg::r#match"
    assert check.rust_module_path("dyn.rs") == "r#dyn"


@needs_cargo
def test_keyword_named_files_compile_in_the_project_tree(cli, tmp_path, target_dir):
    (tmp_path / "dyn.py").write_text("def get(a: int) -> int:\n    return a\n", encoding="utf-8")
    (tmp_path / "loop.py").write_text(
        "def spin(a: int) -> int:\n    return a + 1\n", encoding="utf-8"
    )
    doc = cli(
        "verify", str(tmp_path), "--level", "check", "--json", "--target-dir", target_dir
    ).json
    assert doc["summary"]["failing_functions"] == 0 and doc["summary"]["functions_check_clean"] == 2
