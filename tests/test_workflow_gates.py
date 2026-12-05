"""`done` must not record a unit that is not finished, and must not run Python nobody allowed.

Synthetic one-file units only. Cargo-dependent tests skip without cargo.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from python2rust.agent import finish
from python2rust.verify.check import CheckModule
from tests.conftest import run_cli

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")

ANSWERS: dict[str, Any] = {
    "goal": "full-port", "scope": ["."], "equivalence": "functional", "run_python": "no",
    "oracles": ["existing-tests"], "backend": "none", "review_areas": [], "output_tier": "draft",
}  # fmt: skip


def make(tmp_path: Path, files: dict[str, str], **answers: Any) -> Path:
    for rel, text in files.items():
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8")
    (tmp_path / "a.json").write_text(json.dumps({**ANSWERS, **answers}), encoding="utf-8")
    p = str(tmp_path)
    assert (
        run_cli("init", "--answers", str(tmp_path / "a.json"), "--project", p, "--json").code == 0
    )
    r = run_cli("plan", "--project", p, "--json")
    assert r.code == 0, r.err
    return tmp_path


def done(proj: Path, unit: str, *flags: str):
    return run_cli("done", unit, "--project", str(proj), "--offline", *flags, "--json")


def state(proj: Path) -> dict[str, Any]:
    return json.loads((proj / ".python2rust" / "state.json").read_text(encoding="utf-8"))


# --- (2) every todo!() blocks `done`, wherever it sits ---------------------------------------------


def _module(rust: str, todos: list[dict[str, Any]] | None = None) -> CheckModule:
    return CheckModule("m.py", rust, todos or [], None, None)


def test_todo_findings_see_items_outside_functions_and_ignore_noise():
    rust = (
        '// todo!("in a comment")\n'
        'const S: &str = "unimplemented!( in a string";\n'
        "fn py2rs_todo_t0aaaaaaa() {\n"
        '    todo!("python2rust t0aaaaaaa PY2RS013: class Weird at m.py:11")\n'
        "}\n"
        "pub fn f() -> i64 {\n"
        "    unimplemented!()\n"
        "}\n"
    )
    todo = {"id": "t0aaaaaaa", "line": 11, "rust_line": 3, "kind": "class", "state": "open"}
    got = finish.todo_findings(_module(rust, [todo]))
    assert [(g["id"], g["line"], g["rust_line"]) for g in got] == [
        (None, None, 7),
        ("t0aaaaaaa", 11, 4),
    ]
    assert all(g["rung"] == "todo" and g["file"] == "m.py" for g in got)
    assert finish.todo_findings(_module('// todo!()\nfn f() { let s = "todo!("; }\n')) == []


def test_an_open_core_todo_blocks_even_without_a_stub_call_and_a_patched_one_does_not():
    todos = [
        {"id": "t1111111", "line": 4, "rust_line": 9, "kind": "stmt", "state": "open"},
        {"id": "t2222222", "line": 6, "rust_line": 12, "kind": "stmt", "state": "patched"},
    ]
    got = finish.todo_findings(_module("pub fn f() -> i64 { 1 }\n", todos))
    assert [(g["id"], g["line"]) for g in got] == [("t1111111", 4)]


CLASS_ONLY = "class Weird:\n    def go(self) -> int:\n        return 1\n"
MODULE_LEVEL = "import weird_lib\n\nLIMIT = weird_lib.compute(3)\n\n\ndef ok(a: int) -> int:\n    return a + 1\n"
IN_FUNCTION = "import weird_lib\n\n\ndef f(a: int) -> int:\n    return weird_lib.go(a)\n"


@needs_cargo
@pytest.mark.parametrize(
    "text",
    [CLASS_ONLY, MODULE_LEVEL, IN_FUNCTION],
    ids=["class-only-stub-item", "module-level", "inside-a-function"],
)
def test_done_refuses_a_unit_with_a_todo_anywhere(tmp_path, target_dir, text):
    proj = make(tmp_path, {"pkg/__init__.py": "", "pkg/m.py": text})
    r = done(proj, "pkg.m", "--target-dir", target_dir)
    assert r.code == 1, (r.out, r.err)
    doc = r.json
    assert doc["ok"] is False and doc["recorded"] is False
    todos = [m for m in doc["missing"] if m["rung"] == "todo"]
    assert todos and all(m["file"] == "pkg/m.py" and m["id"] and m["line"] for m in todos)
    assert "pkg.m" not in state(proj)["done"]
    status = run_cli("status", "--project", str(proj), "--json").json
    assert status["phase"] != "complete"


@needs_cargo
def test_done_records_a_unit_without_any_todo(tmp_path, target_dir):
    proj = make(
        tmp_path, {"pkg/__init__.py": "", "pkg/m.py": "def f(a: int) -> int:\n    return a + 1\n"}
    )
    r = done(proj, "pkg.m", "--target-dir", target_dir)
    assert r.code == 0, (r.out, r.err)
    assert r.json["missing"] == [] and r.json["recorded"] is True
