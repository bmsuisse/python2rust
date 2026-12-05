"""Failures are reported as what they are: never swallowed, never relabelled as 'not installed'."""

from __future__ import annotations

import json
import subprocess

import pytest

from python2rust.agent import patches
from python2rust.cli import doctor
from python2rust.errors import UsageError
from python2rust.verify import check, ladder
from python2rust.verify.check import CheckModule
from tests.conftest import DYNAMIC, run_cli


def test_corrupt_stored_patch_is_an_error_not_a_miss(tmp_path):
    store = patches.PatchStore(tmp_path)
    store.save("abc123", "1", {"status": "accepted"})
    (store.dir / "abc123.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(UsageError, match="corrupt"):
        store.load("abc123")
    (store.dir / "abc123.json").unlink()
    with pytest.raises(UsageError, match="incomplete"):
        store.load("abc123")
    assert store.load("never-stored") is None  # absent is fine


def test_corrupt_index_is_an_error_not_a_reset(tmp_path):
    index = tmp_path / ".python2rust" / "cache" / "index.json"
    index.parent.mkdir(parents=True)
    index.write_text("[1, 2", encoding="utf-8")
    with pytest.raises(UsageError, match="corrupt"):
        patches.index_lookup(tmp_path, "x")
    with pytest.raises(UsageError, match="corrupt"):
        patches.update_index(tmp_path, [{"file": "a.py", "todos": []}])
    assert index.read_text(encoding="utf-8") == "[1, 2"  # untouched


def test_corrupt_patch_surfaces_through_the_cli(tmp_path):
    py = tmp_path / "m.py"
    py.write_text(DYNAMIC, encoding="utf-8")
    tid = run_cli("todos", str(py), "--json", "--project", str(tmp_path)).json["todos"][0]["id"]
    store = patches.PatchStore(tmp_path)
    store.save(
        tid, "()", {"status": "accepted", "file": py.as_posix(), "python_snippet_sha256": "x"}
    )
    (store.dir / f"{tid}.json").write_text("garbage", encoding="utf-8")
    r = run_cli("translate", str(py), "--json", "--project", str(tmp_path))
    assert r.code == 2 and "corrupt" in r.json["error"]["message"]


def test_rustfmt_timeout_is_reported_as_a_timeout_not_as_missing(monkeypatch):
    def slow(*a, **k):
        raise subprocess.TimeoutExpired("rustfmt", 60)

    monkeypatch.setattr(ladder.subprocess, "run", slow)
    monkeypatch.setattr(
        ladder.shutil, "which", lambda name: "/usr/bin/rustfmt" if name == "rustfmt" else None
    )
    res = ladder.verify_units([CheckModule("a.rs", "pub fn f() {}\n")], "fmt")
    rung = res["files"][0]["rungs"]["parse"]
    assert rung["status"] == "unverified" and "timed out" in rung["detail"]
    assert "not found" not in rung["detail"]


def test_rustfmt_oserror_is_reported_with_its_message(monkeypatch):
    def boom(*a, **k):
        raise PermissionError("denied")

    monkeypatch.setattr(ladder.subprocess, "run", boom)
    monkeypatch.setattr(ladder.shutil, "which", lambda name: "/usr/bin/rustfmt")
    fmt = ladder.rustfmt_run("fn f() {}")
    assert fmt["available"] is True and "denied" in fmt["error"]


def test_a_truly_missing_binary_is_still_reported_as_missing(monkeypatch):
    monkeypatch.setattr(ladder.shutil, "which", lambda name: None)
    assert ladder.rustfmt_run("fn f() {}")["available"] is False
    assert check.tool_version("cargo") is None


def test_cargo_that_cannot_run_is_failed_with_the_reason(monkeypatch):
    monkeypatch.setattr(check.shutil, "which", lambda name: "/usr/bin/cargo")

    def timeout(*a, **k):
        raise subprocess.TimeoutExpired("cargo", 20)

    monkeypatch.setattr(check.subprocess, "run", timeout)
    res = check.run_check([CheckModule("a.rs", "pub fn f() {}\n")])
    assert res["status"] == "failed" and "timed out" in res["reason"]
    assert res["available"] is True  # it is installed; it just does not run


def test_doctor_reports_a_tool_that_fails_to_run(monkeypatch):
    def boom(tool):
        raise check.ToolError(f"{tool} could not be run: denied")

    monkeypatch.setattr(doctor, "tool_version", boom)
    doc, _ = doctor.doctor_doc()
    entry = next(c for c in doc["checks"] if c["name"] == "cargo")
    assert (
        entry["status"] == "warn"
        and "failed to run" in entry["detail"]
        and "denied" in entry["detail"]
    )
    assert json.dumps(doc)
