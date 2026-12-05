"""`not_clean`: the items the core counts not clean. Reports carry it, `done` is blocked by it."""

from __future__ import annotations

from python2rust.agent.finish import unhealed_not_clean
from tests.conftest import run_cli

SRC = (
    "LIMITS = {'a': 1}\n\n\ndef get(k: str) -> int:\n    return LIMITS[k]\n\n\n"
    "def mystery(x: int) -> int:\n    return unknown(x)\n\n\nprint('loaded')\n"
)


def test_translate_reports_the_not_clean_items_and_a_count(cli, schema_check, tmp_path):
    py = tmp_path / "m.py"
    py.write_text(SRC, encoding="utf-8")
    doc = cli("translate", str(py), "--json", "--project", str(tmp_path)).json
    schema_check("translate", doc)
    entry = doc["files"][0]
    assert "mystery" in entry["not_clean"]  # it holds an open TODO
    assert doc["summary"]["not_clean_count"] == len(entry["not_clean"]) >= 1
    run = run_cli("coverage", str(py), "--level", "none", "--json", "--project", str(tmp_path))
    assert run.json["totals"]["not_clean_count"] == doc["summary"]["not_clean_count"]


def entry(**kw):
    return {"not_clean": ["a", "b"], "todos": [], "patches": [], "source_map": None, **kw}


def test_every_not_clean_item_blocks_when_nothing_replaced_it():
    assert unhealed_not_clean(entry(), "") == ["a", "b"]


def test_an_item_with_its_own_todo_is_reported_as_a_todo_not_twice():
    smap = [
        {"rust_line": 1, "py_file": "m.py", "py_line": 1, "py_end_line": 2, "item": "a"},
        {"rust_line": 6, "py_file": "m.py", "py_line": 5, "py_end_line": 6, "item": "b"},
    ]
    todos = [
        {"id": "t1", "rust_line": 2, "state": "patched"},
        {"id": "t2", "rust_line": 7, "state": "open"},
    ]
    assert (
        unhealed_not_clean(entry(source_map=smap, todos=todos), "") == []
    )  # `a` patched, `b` open
    only_patched = [{"id": "t1", "rust_line": 2, "state": "patched"}]
    assert unhealed_not_clean(entry(source_map=smap, todos=only_patched), "") == ["b"]


def test_a_function_body_patch_heals_the_function_of_that_name():
    from python2rust.agent.patches import py_function_ids

    py = "def a(x: int) -> int:\n    return x\n\n\ndef b(x: int) -> int:\n    return x\n"
    fid = next(k for k, v in py_function_ids(py).items() if v["name"] == "b")
    patches = [{"todo_id": fid, "status": "applied", "detail": "function body"}]
    assert unhealed_not_clean(entry(patches=patches), py) == ["a"]
    rejected = [{"todo_id": fid, "status": "rejected-by-gate", "detail": "x"}]
    assert unhealed_not_clean(entry(patches=rejected), py) == [
        "a",
        "b",
    ]  # only applied patches heal
