"""`verify`: per-function verdicts along the ladder, and the functions_check_clean headline."""

from __future__ import annotations

import json
import shutil

import pytest

from python2rust import ladder
from python2rust.check import CheckModule

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")
needs_rustfmt = pytest.mark.skipif(shutil.which("rustfmt") is None, reason="rustfmt not installed")

PY = "def good() -> int:\n    return 1\n\n\ndef bad() -> int:\n    return 2\n"
RUST = (
    "pub fn good() -> i64 {\n    1\n}\n\npub fn bad() -> i64 {\n    let x: String = 2;\n    2\n}\n"
)
SMAP = [
    {"rust_line": 1, "py_file": "m.py", "py_line": 1, "py_end_line": 2, "item": "good"},
    {"rust_line": 5, "py_file": "m.py", "py_line": 5, "py_end_line": 6, "item": "bad"},
    {"rust_line": 6, "py_file": "m.py", "py_line": 6, "py_end_line": 6, "item": "bad"},
]


@pytest.fixture(scope="module")
def target_dir(tmp_path_factory):
    return str(tmp_path_factory.mktemp("verify-target"))


def by_name(doc, name):
    return next(f for fl in doc["files"] for f in fl["functions"] if f["function"] == name)


@needs_cargo
def test_failing_function_is_isolated_from_its_neighbour(target_dir):
    doc = ladder.verify_units(
        [CheckModule("m.py", RUST, [], PY, SMAP)], "check", target_dir=target_dir
    )
    good, bad = by_name(doc, "good"), by_name(doc, "bad")
    assert good["rungs"]["check"] == "pass" and good["check_clean"] is True
    assert bad["rungs"]["check"] == "fail" and bad["check_clean"] is False
    assert any("mismatched types" in m for m in bad["messages"])
    assert bad["highest_rung"] in (None, "parse", "fmt")  # stops before the failing rung
    summary = ladder.verify_summary(doc["files"], "check")
    assert summary["functions_total"] == 2 and summary["functions_check_clean"] == 1
    assert summary["functions_check_clean_pct"] == 50.0


@needs_cargo
def test_todo_that_compiles_is_not_check_clean(target_dir):
    rust = 'pub fn good() -> i64 {\n    todo!("later")\n}\n'
    smap = [{"rust_line": 1, "py_file": "m.py", "py_line": 1, "py_end_line": 2, "item": "good"}]
    doc = ladder.verify_units(
        [CheckModule("m.py", rust, [], PY, smap)], "check", target_dir=target_dir
    )
    fn = by_name(doc, "good")
    assert fn["rungs"]["check"] == "pass" and fn["has_todo"] is True and fn["check_clean"] is False
    summary = ladder.verify_summary(doc["files"], "check")
    assert summary["functions_check_pass"] >= 1 and summary["functions_check_clean"] == 0


@needs_cargo
def test_function_without_rust_output_is_not_clean(target_dir):
    smap = SMAP[:1]  # nothing maps into `bad`
    doc = ladder.verify_units(
        [CheckModule("m.py", "pub fn good() -> i64 {\n    1\n}\n", [], PY, smap)],
        "check",
        target_dir=target_dir,
    )
    bad = by_name(doc, "bad")
    assert bad["has_item"] is False and bad["check_clean"] is False


@needs_rustfmt
def test_parse_and_fmt_rungs_without_cargo():
    doc = ladder.verify_units(
        [CheckModule("m.py", "pub fn good()  ->i64 { 1 }\n", [], PY, SMAP[:1])], "fmt"
    )
    good = by_name(doc, "good")
    assert good["rungs"] == {"parse": "pass", "fmt": "fail"} and good["highest_rung"] == "parse"
    summary = ladder.verify_summary(doc["files"], "fmt")
    assert summary["functions_check_clean"] is None  # `check` was not reached: no claim


@needs_rustfmt
def test_parse_failure_is_attributed(tmp_path):
    rust = "pub fn good() -> i64 {\n    1\n}\n\npub fn bad( {\n"
    smap = [
        {"rust_line": 1, "py_line": 1, "py_end_line": 2, "item": "good"},
        {"rust_line": 5, "py_line": 5, "py_end_line": 6, "item": "bad"},
    ]
    doc = ladder.verify_units([CheckModule("m.py", rust, [], PY, smap)], "parse")
    assert doc["files"][0]["rungs"]["parse"]["status"] == "fail"


def test_missing_cargo_is_unverified_never_clean(monkeypatch):
    monkeypatch.setattr(ladder.chk.shutil, "which", lambda name: None)
    doc = ladder.verify_units([CheckModule("m.py", RUST, [], PY, SMAP)], "check")
    good = by_name(doc, "good")
    assert good["rungs"]["check"] == "unverified" and good["check_clean"] is False
    summary = ladder.verify_summary(doc["files"], "check")
    assert summary["functions_check_clean"] is None and summary["functions_unverified"] == 2


# --- through the CLI -----------------------------------------------------------------------------


@needs_cargo
def test_cli_verify_json_and_exit_4_on_compile_errors(cli, schema_check, tmp_path, target_dir):
    rs = tmp_path / "m.rs"
    rs.write_text(RUST, encoding="utf-8")
    (tmp_path / "m.rs.map").write_text(json.dumps(SMAP), encoding="utf-8")
    r = cli("verify", str(rs), "--level", "check", "--json", "--target-dir", target_dir)
    doc = r.json
    schema_check("verify", doc)
    assert r.code == 4 and doc["ok"] is False and doc["level"] == "check"
    names = {f["function"]: f for f in doc["files"][0]["functions"]}
    assert names["bad"]["rungs"]["check"] == "fail" and names["good"]["rungs"]["check"] == "pass"


@needs_cargo
def test_cli_verify_clean_python(cli, schema_check, clean_py, target_dir):
    r = cli("verify", str(clean_py), "--level", "check", "--json", "--target-dir", target_dir)
    doc = r.json
    schema_check("verify", doc)
    assert doc["summary"]["functions_check_clean"] == 1 and doc["summary"]["functions_total"] == 1
    assert r.code in (0, 1)  # 1 only if the core's output is not rustfmt-stable


@needs_cargo
def test_cli_check_exits_4_on_compile_errors_and_1_on_todos_only(
    cli, tmp_path, dynamic_py, target_dir
):
    bad = tmp_path / "bad.rs"
    bad.write_text("pub fn f() -> String { 1 }\n", encoding="utf-8")
    assert cli("check", str(bad), "--json", "--target-dir", target_dir).code == 4
    r = cli("check", str(dynamic_py), "--json", "--target-dir", target_dir)
    assert r.json["cargo"]["status"] == "ok" and r.code == 1  # compiles, but a todo!() remains


def test_cli_verify_level_flag_validates(cli, clean_py):
    assert cli("verify", str(clean_py), "--level", "nope").code == 2
