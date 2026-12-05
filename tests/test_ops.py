"""In-process tests against a scripted core: exact contract behaviour, no real translator needed."""

from __future__ import annotations

import pytest

from python2rust import _core, inputs, ops
from python2rust.errors import InternalError
from tests.fake_core import make_core


@pytest.fixture(autouse=True)
def fake_core():
    _core.set_core(make_core())
    yield
    _core.set_core(None)


def src(text: str, name: str = "m.py") -> inputs.Source:
    return inputs.Source(name, name, text)


def test_diagnostics_and_todos_are_sorted_and_enriched():
    [entry] = ops.run_translate([src("TODO")], None)
    assert [d["line"] for d in entry["diagnostics"]] == [2, 9]
    assert [t["id"] for t in entry["todos"]] == ["T1", "T2"]
    t1, t2 = entry["todos"]
    assert t1["hint"] == "hint-early" and t2["hint"] == "hint-late"
    assert t1["rust_file"] is None
    assert "T1" in t1["instruction"] and "line 5 of the generated Rust" in t1["instruction"]
    assert "needs_review" not in t1["instruction"]
    assert "needs_review" in t2["instruction"] and "uses crypto" in t2["instruction"]
    assert entry["status"] == "todo"


def test_exit_codes():
    clean, todo = ops.run_translate([src("a"), src("TODO", "t.py")], None)
    assert ops.exit_code([clean]) == 0
    assert ops.exit_code([clean, todo]) == 1
    crashed = ops.run_translate([src("CRASH")], None)
    assert crashed[0]["status"] == "internal_error" and "boom" in crashed[0]["error"]
    assert ops.exit_code([clean, *crashed]) == 3


def test_one_crash_does_not_lose_the_other_files():
    entries = ops.run_translate([src("CRASH", "a.py"), src("fine", "b.py")], None)
    assert [e["status"] for e in entries] == ["internal_error", "clean"]


def test_unreadable_file_is_an_error_entry():
    [entry] = ops.run_translate([inputs.Source("x.py", "x.py", None, "cannot read x.py")], None)
    assert entry["status"] == "error" and entry["error"] == "cannot read x.py"


def test_summary_counts():
    entries = ops.run_translate([src("a", "a.py"), src("TODO", "b.py")], None)
    s = ops.summarize(entries)
    assert (s["files"], s["files_clean"], s["files_with_todos"]) == (2, 1, 1)
    assert (s["todo_count"], s["needs_review_count"], s["warning_count"]) == (2, 1, 2)
    assert s["functions_total"] == 4 and s["functions_no_todo"] == 2


def test_todos_only_review_filter():
    entries = ops.run_translate([src("TODO")], None)
    doc, code = ops.todos_doc(entries, only_review=True)
    assert [t["id"] for t in doc["todos"]] == ["T2"] and code == 1


def test_coverage_without_ladder_never_claims_check_clean():
    doc, _ = ops.coverage_doc(ops.run_translate([src("TODO")], None))
    t = doc["totals"]
    assert t["functions_check_clean"] is None and t["functions_check_clean_pct"] is None
    assert t["functions_no_todo"] == 1 and t["models_no_todo"] == 0
    assert doc["todos_by_construct"] == {"kind-a": 1, "kind-b": 1}
    assert "n/a (not verified)" in doc["markdown"]


def test_write_outputs_mirrors_names(tmp_path):
    [entry] = ops.run_translate([src("TODO", "pkg/__init__.py")], None)
    ops.write_outputs(entry, "pkg/__init__.py", tmp_path)
    assert (tmp_path / "pkg" / "mod.rs").read_text() == "fn a() {}\n"
    assert all(t["rust_file"].endswith("mod.rs") for t in entry["todos"])
    assert f"{entry['rust_path']}:5" in entry["todos"][0]["instruction"]


def test_collect_rejects_colliding_outputs(tmp_path):
    for d in ("a", "b"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "m.py").write_text("x", encoding="utf-8")
    sources = inputs.collect([str(tmp_path / "a" / "m.py"), str(tmp_path / "b" / "m.py")])
    with pytest.raises(Exception, match="would both be written"):
        inputs.check_rel_collisions(sources)


def test_no_fmt_and_vendor_runtime_are_set_on_the_core_config():
    core = make_core()
    _core.set_core(core)
    ops.run_translate([src("a")], None)
    assert core.seen_configs[-1].format is True and core.seen_configs[-1].vendor_runtime is False
    ops.run_translate([src("a")], None, fmt=False, vendor_runtime=True)
    assert core.seen_configs[-1].format is False and core.seen_configs[-1].vendor_runtime is True


def test_a_core_whose_config_lacks_the_field_is_an_error_not_an_ignored_flag():
    core = make_core()
    core.load_config = lambda path: {"path": path}  # not a dataclass with `format`
    _core.set_core(core)
    with pytest.raises(InternalError, match="--no-fmt"):
        ops.run_translate([src("a")], None, fmt=False)
    ops.run_translate(
        [src("a")], None
    )  # defaults need no change, so nothing is demanded of the core


def test_drift_ledger_is_grouped_in_reports():
    from python2rust import _stub

    core = make_core()
    base = core.translate_source

    def with_drift(source, path="<string>", config=None):
        r = base(source, path, config)
        info = (
            _stub.Diagnostic("PY2RS041", "info", "sum() over ints", path, 1, 0),
            _stub.Diagnostic("PY2RS041", "info", "sum() over ints", path, 2, 0),
            _stub.Diagnostic("PY2RS044", "info", "lower()", path, 3, 0),
        )
        return _stub.TranslateResult(
            r.rust, (*r.diagnostics, *info), r.todos, r.stats, r.source_map
        )

    core.translate_source = with_drift
    _core.set_core(core)
    entries = ops.run_translate([src("a", "a.py"), src("b", "b.py")], None)
    s = ops.summarize(entries)
    assert s["drift_total"] == 6 and s["drift_by_code"] == {"PY2RS041": 4, "PY2RS044": 2}
    assert ops.coverage_doc(entries)[0]["totals"]["drift_by_code"]["PY2RS044"] == 2
    assert "semantic drift notes" in ops.coverage_doc(entries)[0]["markdown"]
    core.DRIFT_CODES = {"PY2RS044"}  # a core that names its drift codes: only those count
    assert ops.summarize(entries)["drift_by_code"] == {"PY2RS044": 2}
