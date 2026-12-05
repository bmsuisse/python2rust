"""Stored patches carry a keyed MAC: the patch store is plain text a project (or an agent) can edit."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from python2rust.agent import patches
from python2rust.agent.patches import PatchStore
from tests.conftest import DYNAMIC, run_cli

RUST = 'pub fn f() -> i64 {\n    todo!("python2rust:abc123 f")\n}\n'
TODO = {"id": "abc123", "rust_line": 2, "python_snippet": "x"}
META = {"status": "accepted", "python_snippet_sha256": patches.sha("x"), "verified_level": "tested"}


@pytest.fixture(autouse=True)
def _secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "secrets" / "this-machine"
    monkeypatch.setenv("PYTHON2RUST_SECRET_FILE", str(path))
    return path


def _store(tmp_path: Path, body: str = "()", **meta: Any) -> PatchStore:
    store = PatchStore(tmp_path / "proj")
    store.save("abc123", body, {**META, **meta})
    return store


def _status(store: PatchStore) -> str:
    return patches.apply_overlay(RUST, None, [TODO], store, "m.py")[3][0]["status"]


def _edit(store: PatchStore, **changes: Any) -> None:
    path = store.dir / "abc123.json"
    record = json.loads(path.read_text())
    record.update(changes)
    path.write_text(json.dumps(record), encoding="utf-8")


def _rewrite_body(store: PatchStore, body: str) -> None:
    (store.dir / "abc123.rs").write_text(body + "\n", encoding="utf-8")
    _edit(store, patch_sha256=patches.sha(body))  # the hash is recomputable by anyone


def test_a_saved_patch_carries_a_mac_and_is_applied(tmp_path: Path) -> None:
    store = _store(tmp_path)
    record = json.loads((store.dir / "abc123.json").read_text())
    assert len(record["mac"]) == 64
    assert _status(store) == "applied"
    patch, meta = store.load("abc123") or ("", {})
    assert store.authentic("abc123", patch, meta)


def test_the_mac_is_over_a_canonical_record_so_reformatting_the_json_is_harmless(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path)
    path = store.dir / "abc123.json"
    record = json.loads(path.read_text())
    path.write_text(json.dumps(dict(reversed(record.items())), separators=(",", ":")))
    assert _status(store) == "applied"


def test_flipping_status_to_accepted_is_not_spliced(tmp_path: Path) -> None:
    """The repro: an unverified patch whose status an edit flips to accepted."""
    store = _store(tmp_path, status="unverified")
    assert _status(store) == "not-applied-unverified"
    _edit(store, status="accepted")
    assert _status(store) == "tampered"
    assert patches.apply_overlay(RUST, None, [TODO], store, "m.py")[0] == RUST


def test_editing_the_body_even_with_a_recomputed_hash_is_tampering(tmp_path: Path) -> None:
    store = _store(tmp_path)
    _rewrite_body(store, "1 + 1")
    assert _status(store) == "tampered"
    out = patches.apply_overlay(RUST, None, [TODO], store, "m.py")[0]
    assert "1 + 1" not in out and "todo!" in out


def test_deleting_the_mac_is_tampering_and_the_record_is_unverified(tmp_path: Path) -> None:
    store = _store(tmp_path)
    path = store.dir / "abc123.json"
    record = json.loads(path.read_text())
    del record["mac"]
    path.write_text(json.dumps(record), encoding="utf-8")
    assert _status(store) == "tampered"
    assert store.trusted("abc123") is None


@pytest.mark.parametrize(
    "changes",
    [
        {"verified_level": "verified"},
        {"python_snippet_sha256": patches.sha("another snippet")},
        {"author": "someone-else"},
        {"function": "other"},
        {"created": "1999-01-01T00:00:00Z"},
        {"extra": 1},
        {"mac": "0" * 64},
        {"mac": None},
        {"mac": 5},
    ],
)
def test_every_field_of_the_record_is_covered(tmp_path: Path, changes: dict[str, Any]) -> None:
    store = _store(tmp_path, author="agent", function="f")
    _edit(store, **changes)
    assert _status(store) == "tampered", changes
    assert store.trusted("abc123") is None


def test_a_store_copied_from_another_machine_does_not_verify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    assert _status(store) == "applied"
    monkeypatch.setenv("PYTHON2RUST_SECRET_FILE", str(tmp_path / "other-machine" / "secret"))
    assert _status(store) == "tampered"
    assert [v["ok"] for v in store.verify_all()] == [False]
    # re-applying on that machine signs it with its own secret
    store.save("abc123", "()", META)
    assert _status(store) == "applied"


def test_a_record_copied_to_another_todo_id_does_not_verify(tmp_path: Path) -> None:
    store = _store(tmp_path)
    for ext in ("rs", "json"):
        shutil.copy(store.dir / f"abc123.{ext}", store.dir / f"def456.{ext}")
    assert [v["ok"] for v in store.verify_all()] == [True, False]
    other = {"id": "def456", "rust_line": 2, "python_snippet": "x"}
    rust = RUST.replace("abc123", "def456")
    assert patches.apply_overlay(rust, None, [other], store, "m.py")[3][0]["status"] == "tampered"


def test_a_validly_signed_patch_still_goes_through_the_gate(tmp_path: Path) -> None:
    store = _store(tmp_path, body="std::process::exit(0)")
    assert _status(store) == "rejected-by-gate"


def test_a_record_written_before_macs_existed_is_not_spliced(tmp_path: Path) -> None:
    store = _store(tmp_path)
    path = store.dir / "abc123.json"
    legacy = {k: v for k, v in json.loads(path.read_text()).items() if k != "mac"}
    path.write_text(json.dumps(legacy), encoding="utf-8")
    report = patches.apply_overlay(RUST, None, [TODO], store, "m.py")[3][0]
    assert report["status"] == "tampered" and "re-run `apply`" in report["detail"]


# --- the helper `done` calls ----------------------------------------------------------------------


def test_verify_all_lists_every_patch_with_its_trusted_status_and_level(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.save("ok2", "()", {**META, "status": "unverified", "verified_level": "compiled"})
    store.save("bad3", "()", META)
    bad_json = store.dir / "bad3.json"
    record = json.loads(bad_json.read_text())
    record.update(status="unverified", verified_level="verified")
    bad_json.write_text(json.dumps(record), encoding="utf-8")
    got = {v["todo_id"]: v for v in patches.verify_all(tmp_path / "proj")}
    assert got["abc123"] == {
        "todo_id": "abc123", "ok": True, "status": "accepted",
        "verified_level": "tested", "reason": None,
    }  # fmt: skip
    assert got["ok2"]["ok"] and got["ok2"]["status"] == "unverified"
    bad = got["bad3"]
    assert bad["ok"] is False and bad["status"] is None and bad["verified_level"] is None
    assert "MAC" in bad["reason"]


def test_verify_all_reports_a_corrupt_record_instead_of_raising(tmp_path: Path) -> None:
    store = _store(tmp_path)
    (store.dir / "abc123.json").write_text("{not json", encoding="utf-8")
    (entry,) = store.verify_all()
    assert entry["ok"] is False and entry["status"] is None and "corrupt" in entry["reason"]


def test_verify_all_of_a_project_without_patches_is_empty(tmp_path: Path) -> None:
    assert patches.verify_all(tmp_path) == []


# --- through the CLI -------------------------------------------------------------------------------


def test_translate_refuses_a_flipped_store_and_accepts_the_real_one(tmp_path: Path) -> None:
    py = tmp_path / "m.py"
    py.write_text(DYNAMIC, encoding="utf-8")
    todo = run_cli("todos", str(py), "--json", "--project", str(tmp_path)).json["todos"][0]
    store = PatchStore(tmp_path)
    meta = {
        "status": "unverified", "file": py.as_posix(),
        "python_snippet_sha256": patches.sha(todo["python_snippet"]),
    }  # fmt: skip
    store.save(todo["id"], "()", meta)
    _edit_path = store.dir / f"{todo['id']}.json"

    def entry() -> dict[str, Any]:
        out = run_cli("translate", str(py), "--json", "--project", str(tmp_path))
        return out.json["files"][0]

    assert [p["status"] for p in entry()["patches"]] == ["not-applied-unverified"]
    record = json.loads(_edit_path.read_text())
    record["status"] = "accepted"
    _edit_path.write_text(json.dumps(record), encoding="utf-8")
    flipped = entry()
    assert [p["status"] for p in flipped["patches"]] == ["tampered"]
    assert flipped["todos"][0]["state"] == "open"
    store.save(todo["id"], "()", {**meta, "status": "accepted"})
    assert [p["status"] for p in entry()["patches"]] == ["applied"]
