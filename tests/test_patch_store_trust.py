"""The patch store is plain text on disk: a stored patch is re-checked before it is spliced."""

from __future__ import annotations

import json

import pytest

from python2rust.agent import patches
from python2rust.cli import ops
from python2rust.cli.inputs import Source
from tests.conftest import DYNAMIC, run_cli

CLEAN_FN = "def add(a: int, b: int) -> int:\n    return a + b\n"


@pytest.fixture
def proj(tmp_path):
    py = tmp_path / "m.py"
    py.write_text(DYNAMIC, encoding="utf-8")
    tid = run_cli("todos", str(py), "--json", "--project", str(tmp_path)).json["todos"][0]["id"]
    return tmp_path, py, tid


def _save(project, py, tid, patch, **meta):
    store = patches.PatchStore(project)
    base = {
        "status": "accepted",
        "file": py.as_posix(),
        "python_snippet_sha256": patches.sha(
            run_cli("todos", str(py), "--json", "--project", str(project)).json["todos"][0][
                "python_snippet"
            ]
        ),
    }
    store.save(tid, patch, {**base, **meta})
    return store


def _translate(project, py, *extra):
    r = run_cli("translate", str(py), "--json", "--project", str(project), *extra)
    return r, r.json["files"][0]


def test_a_patch_saved_by_the_tool_still_applies(proj, schema_check):
    project, py, tid = proj
    _save(project, py, tid, "()")
    r, entry = _translate(project, py)
    schema_check("translate", r.json)
    assert entry["patches"] == [{"todo_id": tid, "status": "applied", "detail": None}]
    meta = json.loads((project / ".python2rust/patches" / f"{tid}.json").read_text())
    assert meta["patch_sha256"] == patches.sha("()")


def test_editing_the_rs_file_after_the_fact_is_tampering(proj, schema_check):
    project, py, tid = proj
    _save(project, py, tid, "()")
    (project / ".python2rust/patches" / f"{tid}.rs").write_text(
        "std::process::exit(0)\n", encoding="utf-8"
    )
    r, entry = _translate(project, py)
    schema_check("translate", r.json)
    assert [p["status"] for p in entry["patches"]] == ["tampered"]
    assert "exit(0)" not in entry["rust"] and entry["status"] == "todo"
    assert entry["todos"][0]["state"] == "open"  # the TODO is still open, never silently fixed


def test_flipping_status_and_forging_the_hash_is_caught_by_the_mac(proj, schema_check):
    """The hash is recomputable by anyone who can edit the files; the MAC is not."""
    project, py, tid = proj
    store = _save(project, py, tid, "()", status="unverified")
    evil = "std::process::exit(0)"
    (store.dir / f"{tid}.rs").write_text(evil + "\n", encoding="utf-8")
    meta = json.loads((store.dir / f"{tid}.json").read_text())
    meta.update(status="accepted", patch_sha256=patches.sha(evil))
    (store.dir / f"{tid}.json").write_text(json.dumps(meta), encoding="utf-8")
    r, entry = _translate(project, py)
    schema_check("translate", r.json)
    (rep,) = entry["patches"]
    assert rep["status"] == "tampered" and "MAC" in rep["detail"]
    assert "exit(0)" not in entry["rust"] and entry["todos"][0]["state"] == "open"


def test_a_patch_without_a_recorded_hash_is_refused(proj):
    project, py, tid = proj
    store = _save(project, py, tid, "()")
    meta = json.loads((store.dir / f"{tid}.json").read_text())
    del meta["patch_sha256"]
    (store.dir / f"{tid}.json").write_text(json.dumps(meta), encoding="utf-8")
    _, entry = _translate(project, py)
    assert [p["status"] for p in entry["patches"]] == ["tampered"]


def test_a_stored_patch_that_the_gate_would_reject_today_is_not_spliced(proj):
    project, py, tid = proj
    _save(project, py, tid, "todo!()")  # e.g. stored by an older version, or by hand
    _, entry = _translate(project, py)
    assert [p["status"] for p in entry["patches"]] == ["rejected-by-gate"]
    assert "todo!" in entry["patches"][0]["detail"]


def test_the_projects_allow_list_applies_to_stored_patches_too(proj, tmp_path):
    project, py, tid = proj
    _save(project, py, tid, "std::env::var(tid).ok().map(|v| v.len() as i64).unwrap_or(0)")
    cfg = project / "p.toml"
    cfg.write_text('[patch_gate]\nallow = ["std::env", "std::fs"]\n', encoding="utf-8")
    _, plain = _translate(project, py)
    assert [p["status"] for p in plain["patches"]] == ["rejected-by-gate"]
    _, relaxed = _translate(project, py, "--config", str(cfg))
    assert [p["status"] for p in relaxed["patches"]] == ["applied"]


def test_apply_overlay_takes_the_allow_list_as_a_parameter(tmp_path):
    rust = 'pub fn f() -> i64 {\n    todo!("python2rust:abc123 f")\n}\n'
    todo = {"id": "abc123", "rust_line": 2, "python_snippet": "x"}
    fix = 'std::fs::read("p").map(|b| b.len() as i64).unwrap_or(0)'
    store = patches.PatchStore(tmp_path)
    store.save("abc123", fix, {"status": "accepted", "python_snippet_sha256": patches.sha("x")})
    refused = patches.apply_overlay(rust, None, [todo], store, "m.py")[3]
    assert refused[0]["status"] == "rejected-by-gate"
    allowed = patches.apply_overlay(rust, None, [todo], store, "m.py", allow=["std::fs"])[3]
    assert allowed[0]["status"] == "applied"


def _fn_store(tmp_path, body, **meta):
    info = next(iter(patches.py_function_ids(CLEAN_FN).items()))
    pid, fn = info
    store = patches.PatchStore(tmp_path)
    store.save(
        pid, body,
        {"kind": "function-body", "file": "m.py", "status": "accepted",
         "python_snippet_sha256": patches.sha(fn["snippet"]), **meta},
    )  # fmt: skip
    return store, pid


def _fn_entry(store):
    return ops.translate_one(Source("m.py", "m.py", CLEAN_FN, None), None, store=store)


def test_function_body_patches_are_rechecked_like_todo_patches(tmp_path):
    """Hash and MAC first, then the gate (a validly signed bad patch: see the next test)."""
    store, pid = _fn_store(tmp_path, "a * 2 + b")
    entry = _fn_entry(store)
    assert entry["patches"] == [{"todo_id": pid, "status": "applied", "detail": "function body"}]
    assert "a * 2 + b" in entry["rust"]

    (store.dir / f"{pid}.rs").write_text("std::process::exit(0)\n", encoding="utf-8")
    assert [p["status"] for p in _fn_entry(store)["patches"]] == ["tampered"]

    meta = json.loads((store.dir / f"{pid}.json").read_text())
    meta["patch_sha256"] = patches.sha("std::process::exit(0)")
    (store.dir / f"{pid}.json").write_text(json.dumps(meta), encoding="utf-8")
    entry = _fn_entry(store)
    assert [p["status"] for p in entry["patches"]] == [
        "tampered"
    ]  # the hash is forgeable, the MAC not
    assert "exit(0)" not in entry["rust"]


def test_a_validly_signed_function_body_that_the_gate_rejects_is_not_spliced(tmp_path):
    store, _ = _fn_store(
        tmp_path, "std::process::exit(0)"
    )  # signed by this machine, e.g. an old tool
    entry = _fn_entry(store)
    assert [p["status"] for p in entry["patches"]] == ["rejected-by-gate"]
    assert "exit(0)" not in entry["rust"]


def test_function_body_patch_for_a_changed_snippet_is_stale(tmp_path):
    store, _ = _fn_store(tmp_path, "a + b", python_snippet_sha256=patches.sha("def other(): ..."))
    assert [p["status"] for p in _fn_entry(store)["patches"]] == ["stale"]
