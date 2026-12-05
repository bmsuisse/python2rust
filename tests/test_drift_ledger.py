"""The core's drift ledger (where Rust may differ from Python) is shown by every report."""

from __future__ import annotations

from python2rust.core import translate_source

# `a + b` on ints is checked i64 arithmetic: the core records drift PY2RS041 for it
DRIFTY = "def add(a: int, b: int) -> int:\n    return a + b\n"
NO_DRIFT = "NAME: str = 'x'\n"


def test_translate_json_has_a_per_file_ledger_and_summary_counts(cli, schema_check, tmp_path):
    (tmp_path / "d.py").write_text(DRIFTY, encoding="utf-8")
    expected = translate_source(DRIFTY, str(tmp_path / "d.py")).drift
    assert expected, "the core no longer reports drift for checked i64 arithmetic"
    r = cli("translate", str(tmp_path / "d.py"), "--json")
    doc = r.json
    schema_check("translate", doc)
    [entry] = doc["files"]
    assert [d["code"] for d in entry["drift"]] == [d["code"] for d in expected]
    assert entry["drift"][0]["line"] == 2 and entry["drift"][0]["construct"]
    assert doc["summary"]["drift_count"] == len(expected)
    assert doc["summary"]["drift_by_code"] == {"PY2RS041": len(expected)}
    assert entry["stats"]["drift.PY2RS041"] == len(expected)  # the core's own stats agree
    assert f"{len(expected)} drift note(s)" in r.err


def test_a_file_without_drift_has_an_empty_ledger(cli, tmp_path):
    (tmp_path / "n.py").write_text(NO_DRIFT, encoding="utf-8")
    doc = cli("translate", str(tmp_path / "n.py"), "--json").json
    assert doc["files"][0]["drift"] == [] and doc["summary"]["drift_count"] == 0


def test_coverage_json_and_markdown_show_the_ledger(cli, schema_check, tmp_path):
    (tmp_path / "d.py").write_text(DRIFTY, encoding="utf-8")
    doc = cli("coverage", str(tmp_path / "d.py"), "--json").json
    schema_check("coverage", doc)
    assert doc["totals"]["drift_count"] == 1 and doc["totals"]["drift_by_code"] == {"PY2RS041": 1}
    md = doc["markdown"]
    assert "| drift notes" in md and "| PY2RS041 | 1 |" in md and "int is i64" in md
    assert cli("coverage", str(tmp_path / "d.py")).out == md


def test_verify_json_carries_the_ledger_totals(cli, schema_check, tmp_path):
    (tmp_path / "d.py").write_text(DRIFTY, encoding="utf-8")
    r = cli("verify", str(tmp_path / "d.py"), "--level", "parse", "--json")
    schema_check("verify", r.json)
    assert r.json["summary"]["drift_count"] == 1
    assert r.json["files"][0]["translation_status"] == "clean"


def test_recursion_is_not_classified_clean(cli, schema_check, tmp_path):
    path = tmp_path / "recurse.py"
    path.write_text("def count(n: int) -> int:\n    return count(n - 1) if n else 0\n")
    run = cli("translate", str(path), "--json")
    doc = run.json
    schema_check("translate", doc)
    assert run.code == 1
    assert doc["files"][0]["status"] == "not_clean"
    assert doc["files"][0]["not_clean"] == ["count"]
    assert doc["summary"]["files_clean"] == 0
    assert doc["summary"]["files_not_clean"] == 1
