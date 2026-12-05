"""`apply` runs the module's translated tests: a fix that breaks one is rejected, and one whose
tests cannot run is never accepted."""

from __future__ import annotations

import json
import shutil
import types
from typing import Any

import pytest

from python2rust import _core
from python2rust.agent import apply
from python2rust.agent.patches import PatchStore
from python2rust.core import Config, Todo, TranslateResult

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")

PY = 'def double(x: int) -> int:\n    return eval("x * 2")\n'
RUST = (
    "pub fn double(x: i64) -> i64 {\n"
    '    todo!("python2rust fn1abc PY2RS001: not translated")\n'
    "}\n\n"
    "#[cfg(test)]\nmod tests {\n    #[test]\n    fn doubles() {\n        assert_eq!(super::double(2), 4);\n    }\n}\n"
)
SMAP = [{"rust_line": 1, "py_file": "m.py", "py_line": 1, "py_end_line": 2, "item": "double"}]


def make_core(rust: str = RUST) -> Any:
    mod: Any = types.ModuleType("scripted_core")
    mod.DIAGNOSTIC_CODES = {"PY2RS001": "x"}
    mod.load_config = lambda path: Config()

    def translate_source(source, path="<string>", config=None):
        todo = Todo(
            "fn1abc", "PY2RS001", path, 2, 'eval("x * 2")', "pub fn double(x: i64) -> i64 {", 2,
            "function-body", False, None,
        )  # fmt: skip
        smap: Any = [dict(e, py_file=path) for e in SMAP]
        return TranslateResult(rust, (), (todo,), {"functions_total": 1}, smap)

    mod.translate_source = translate_source
    return mod


@pytest.fixture
def scripted():
    _core.set_core(make_core())
    yield
    _core.set_core(None)


def run(tmp_path, patch: str, **kw):
    py = tmp_path / "m.py"
    py.write_text(PY, encoding="utf-8")
    return apply.apply_patch(
        "fn1abc", patch, paths=[str(py)], config_path=None, project=str(tmp_path), author="t",
        offline=True, **kw,
    )  # fmt: skip


@needs_cargo
def test_a_fix_that_passes_the_module_tests_is_accepted(scripted, tmp_path):
    doc, code = run(tmp_path, "x * 2")
    assert code == 0 and doc["status"] == "accepted"
    assert doc["verification"]["test_rung"] == "pass"


@needs_cargo
def test_a_fix_that_breaks_a_test_is_rejected_and_not_stored(scripted, tmp_path):
    doc, code = run(tmp_path, "x + 1")  # compiles, but double(2) is 3
    assert code == 4 and doc["status"] == "failed" and "tests fail" in doc["reason"]
    assert (
        doc["verification"]["rungs"]["check"] == "pass"
        and doc["verification"]["test_rung"] == "fail"
    )
    assert not (tmp_path / ".python2rust" / "patches").exists()


@needs_cargo
def test_a_module_without_tests_reports_none(tmp_path):
    _core.set_core(make_core(RUST.split("#[cfg(test)]")[0]))
    try:
        doc, code = run(tmp_path, "x * 2")
    finally:
        _core.set_core(None)
    assert code == 0 and doc["verification"]["test_rung"] == "none"


def test_tests_that_cannot_run_mean_unverified_never_accepted(scripted, tmp_path, monkeypatch):
    real = apply.ladder.verify_units

    def fake(modules, level="check", **kw):
        out = real(modules, level, **kw)
        if kw.get("only") == ("test",):
            out["files"][0]["rungs"]["test"] = {
                "status": "unverified",
                "errors": 0,
                "detail": "cargo test timed out",
            }
        return out

    monkeypatch.setattr(apply.ladder, "verify_units", fake)
    if shutil.which("cargo") is None:
        pytest.skip("needs the check rung to pass first")
    doc, code = run(tmp_path, "x * 2")
    assert code == 1 and doc["status"] == "unverified" and "tests" in doc["reason"]
    meta = json.loads((tmp_path / ".python2rust/patches/fn1abc.json").read_text())
    assert meta["status"] == "unverified"
    assert PatchStore(tmp_path).load("fn1abc") is not None


@needs_cargo
def test_require_equiv_without_run_python_is_unverified(scripted, tmp_path):
    doc, code = run(tmp_path, "x * 2", require_equiv=True)
    assert code == 1 and doc["status"] == "unverified" and "--run-python" in doc["reason"]
    assert (
        json.loads((tmp_path / ".python2rust/patches/fn1abc.json").read_text())["status"]
        == "unverified"
    )
