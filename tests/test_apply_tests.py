"""`apply` runs the module's translated tests: a fix that breaks one is rejected, and one whose
tests cannot run is never accepted."""

from __future__ import annotations

import dataclasses
import json
import shutil
import types
from collections.abc import Sequence
from typing import Any

import pytest

from python2rust import _core
from python2rust.agent import apply
from python2rust.agent.patches import PatchStore
from python2rust.core import Config, Todo, TranslateResult
from python2rust.verify import check as chk

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")

PY = 'def double(x: int) -> int:\n    return eval("x * 2")\n'
RUST = (
    "pub fn double(x: i64) -> i64 {\n"
    '    todo!("python2rust fn1abc PY2RS001: not translated")\n'
    "}\n\n"
    "#[cfg(test)]\nmod tests {\n    #[test]\n    fn doubles() {\n        assert_eq!(super::double(2), 4);\n    }\n}\n"
)
SMAP = [{"rust_line": 1, "py_file": "m.py", "py_line": 1, "py_end_line": 2, "item": "double"}]


TEST_ENTRY = {
    "py_id": "m.py::test_doubles", "py_file": "m.py", "py_line": 1, "rust_name": "tests::doubles",
    "status": "translated", "reason": None, "label": None,
}  # fmt: skip


def make_core(
    rust: str = RUST,
    todo_id: str = "fn1abc",
    py: str = PY,
    smap: list[dict[str, Any]] = SMAP,
    *,
    tests: Sequence[Any] = (),
    ids: tuple[str, ...] = ("fn1abc",),
) -> Any:
    """A core that returns `rust` with one TODO per id in `ids` (todo!() carrying the id)."""
    mod: Any = types.ModuleType("scripted_core")
    mod.DIAGNOSTIC_CODES = {"PY2RS001": "x"}
    mod.load_config = lambda path: Config()

    def translate_source(source, path="<string>", config=None):
        todos = []
        for tid in ids:
            line = next(
                n for n, text in enumerate(rust.splitlines(), 1) if f"python2rust {tid} " in text
            )
            todos.append(
                Todo(
                    tid,
                    "PY2RS001",
                    path,
                    2,
                    "eval(...)",
                    "pub fn f() {",
                    line,
                    "function-body",
                    False,
                    None,
                )
            )
        mapped: Any = [dict(e, py_file=path) for e in smap]
        return TranslateResult(
            rust, (), tuple(todos), {"functions_total": 1}, mapped, tests=tuple(tests)
        )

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
    real = chk.run_cargo

    def fake(modules, sub="check", **kw):
        if sub != "test":
            return real(modules, sub, **kw)
        return chk.CargoRun("failed", "cargo test timed out after 300s", available=True)

    monkeypatch.setattr(chk, "run_cargo", fake)
    if shutil.which("cargo") is None:
        pytest.skip("needs the check rung to pass first")
    doc, code = run(tmp_path, "x * 2")
    assert code == 1 and doc["status"] == "unverified" and "tests" in doc["reason"]
    assert "timed out" in doc["reason"]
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


# --- a doctest block is documentation, and a failing test run is a test failure ---------------------

DOC_RUST = (
    "use python2rust_rt as rt;\n\n"
    "/// Double it.\n///\n///     >>> double(3)\n///     6\n"  # an indented block: rustdoc compiles it
    + RUST.replace("mod tests {\n", "mod tests {\n    use super::*;\n")
    .replace("fn doubles() {", "fn doubles() -> Result<(), rt::PyError> {")
    .replace("double(2), 4);\n", "double(2), 4);\n        Ok(())\n")
)


def make_doc_core() -> Any:
    core = make_core(DOC_RUST)
    plain = core.translate_source

    def translate_source(source, path="<string>", config=None):
        res = plain(source, path, config)
        smap: Any = [dict(e, rust_line=7, py_file=path) for e in SMAP]
        todo = dataclasses.replace(res.todos[0], rust_line=8)
        return dataclasses.replace(res, source_map=smap, todos=(todo,))

    core.translate_source = translate_source
    return core


@needs_cargo
def test_a_doc_block_that_rustdoc_cannot_compile_does_not_fail_the_test_run(tmp_path):
    _core.set_core(make_doc_core())
    try:
        doc, code = run(tmp_path, "x * 2")
    finally:
        _core.set_core(None)
    assert code == 0 and doc["status"] == "accepted", doc["reason"]
    assert doc["verification"]["test_rung"] == "pass"
    assert [t["test"] for t in doc["verification"]["tests"]["passed"]] == ["m000::tests::doubles"]


def _cargo_run(text: str, returncode: int = 101, stderr: str = "") -> chk.CargoRun:
    return chk.CargoRun("ran", returncode=returncode, text=text, stderr=stderr)


def test_exit_101_with_test_output_is_not_a_dependency_failure():
    failed = _cargo_run(
        "running 1 test\ntest m000::tests::t ... FAILED\n\ntest result: FAILED. 0 passed"
    )
    assert not chk._resolution_failed(failed)  # no std-only retry
    assert chk.cargo_failure(failed, []) is None
    assert chk.has_test_output(failed)


def test_a_failed_cargo_run_without_test_output_is_still_a_cargo_failure():
    broken = _cargo_run("", 101, "error: failed to select a version for `serde`")
    assert chk._resolution_failed(broken)
    assert "cargo exited 101" in (chk.cargo_failure(broken, []) or "")


@needs_cargo
def test_a_failing_test_is_reported_by_name_and_python_id(tmp_path):
    _core.set_core(make_core(tests=[TEST_ENTRY]))
    try:
        doc, code = run(tmp_path, "x + 1")
    finally:
        _core.set_core(None)
    assert code == 4 and doc["status"] == "failed"
    assert "m000::tests::doubles [m.py::test_doubles]" in doc["reason"]
    (bad,) = doc["verification"]["tests"]["failed"]
    assert bad["test"] == "m000::tests::doubles" and bad["py_id"] == "m.py::test_doubles"
    assert "left == right" in bad["message"]


# --- several TODOs in one module: each fix is judged by the tests that do not reach another one ---

PY2 = (
    "def double(x: int) -> int:\n    return eval('x * 2')\n\n"
    "def triple(x: int) -> int:\n    return eval('x * 3')\n\n"
    "def ident(x: int) -> int:\n    return x\n"
)
RUST2 = """\
pub fn double(x: i64) -> i64 {
    todo!("python2rust fn1abc PY2RS001: not translated")
}

pub fn triple(x: i64) -> i64 {
    todo!("python2rust fn2abc PY2RS001: not translated")
}

pub fn ident(x: i64) -> i64 {
    x
}

pub const OPS: [fn(i64) -> i64; 1] = [triple];

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn doubles() {
        assert_eq!(double(2), 4);
    }

    #[test]
    fn triples() {
        assert_eq!(triple(2), 6);
    }

    #[test]
    fn identity() {
        assert_eq!(ident(2), 2);
    }

    #[test]
    fn through_the_table() {
        assert_eq!(OPS[0](2), 6);
    }
}
"""
SMAP2 = [
    {"rust_line": 1, "py_file": "m.py", "py_line": 1, "py_end_line": 2, "item": "double"},
    {"rust_line": 5, "py_file": "m.py", "py_line": 4, "py_end_line": 5, "item": "triple"},
    {"rust_line": 9, "py_file": "m.py", "py_line": 7, "py_end_line": 8, "item": "ident"},
]


def _entry(rust_name: str, py_name: str) -> dict[str, Any]:
    return {
        "py_id": f"m.py::{py_name}", "py_file": "m.py", "py_line": 1,
        "rust_name": f"tests::{rust_name}", "status": "translated", "reason": None, "label": None,
    }  # fmt: skip


TESTS2 = [
    _entry("doubles", "test_doubles"),
    _entry("triples", "test_triples"),
    _entry("identity", "test_identity"),
    _entry("through_the_table", "test_table"),
]


@pytest.fixture
def two_todos():
    _core.set_core(make_core(RUST2, "fn1abc", PY2, SMAP2, tests=TESTS2, ids=("fn1abc", "fn2abc")))
    yield
    _core.set_core(None)


def run2(tmp_path, todo: str, patch: str, **kw):
    py = tmp_path / "m.py"
    py.write_text(PY2, encoding="utf-8")
    return apply.apply_patch(
        todo, patch, paths=[str(py)], config_path=None, project=str(tmp_path), author="t",
        offline=True, **kw,
    )  # fmt: skip


@needs_cargo
def test_each_fix_of_a_module_with_two_todos_is_accepted_by_the_tests_that_do_not_reach_the_other(
    two_todos, tmp_path
):
    doc, code = run2(tmp_path, "fn1abc", "x * 2")
    assert code == 0 and doc["status"] == "accepted", doc["reason"]
    tests = doc["verification"]["tests"]
    assert doc["verification"]["test_rung"] == "pass"
    passed = {t["py_id"] for t in tests["passed"]}
    assert passed == {"m.py::test_doubles", "m.py::test_identity"}  # run, and they pass
    # listed, counted neither passed nor failed: triples reaches triple(), the table holds it
    skipped = {t["py_id"]: t["why"] for t in tests["skipped_todo"]}
    assert set(skipped) == {"m.py::test_triples", "m.py::test_table"}
    assert "reaches an open TODO (triple)" in skipped["m.py::test_triples"]
    assert (
        "panicked at an open todo!()" in skipped["m.py::test_table"]
    )  # the static reach missed it
    assert tests["failed"] == []
    code2 = run2(tmp_path, "fn2abc", "x * 3")[1]
    assert code2 == 0  # the other TODO is fixed independently; double() is now fixed too


@needs_cargo
def test_a_wrong_fix_is_still_rejected_by_a_test_that_does_not_reach_another_todo(
    two_todos, tmp_path
):
    doc, code = run2(tmp_path, "fn1abc", "x + 1")
    assert code == 4 and doc["status"] == "failed"
    assert [t["py_id"] for t in doc["verification"]["tests"]["failed"]] == ["m.py::test_doubles"]
    assert not (tmp_path / ".python2rust" / "patches").exists()


@needs_cargo
def test_a_test_that_fails_for_another_reason_is_not_hidden_by_the_todo_skip(tmp_path):
    rust = RUST2.replace("assert_eq!(ident(2), 2)", "assert_eq!(ident(2), 3)")
    _core.set_core(make_core(rust, "fn1abc", PY2, SMAP2, tests=TESTS2, ids=("fn1abc", "fn2abc")))
    try:
        doc, code = run2(tmp_path, "fn1abc", "x * 2")
    finally:
        _core.set_core(None)
    assert code == 4 and doc["status"] == "failed"
    assert [t["py_id"] for t in doc["verification"]["tests"]["failed"]] == ["m.py::test_identity"]


@needs_cargo
def test_cargo_test_runs_the_library_tests_only(monkeypatch):
    seen: list[list[str]] = []

    def fake_exec(cmd, sub, timeout, run, cwd=None):
        seen.append(cmd)
        run.status, run.returncode = "ran", 0

    monkeypatch.setattr(chk, "_exec", fake_exec)
    mod = chk.CheckModule("m.py", "pub fn f() {}\n")
    chk.run_cargo([mod], "test", test_args=["--exact", "--skip", "m000::tests::t"])
    cmd = seen[0]
    assert "--lib" in cmd[: cmd.index("--")]  # no rustdoc run: a `///` block is not a test
    assert cmd[cmd.index("--") + 1 :] == ["--exact", "--skip", "m000::tests::t"]


@needs_cargo
def test_a_failing_test_of_a_module_using_the_runtime_is_a_test_failure_not_a_dependency_one(
    tmp_path,
):
    # exit 101 without a rustc error used to look like an unresolvable dependency table: cargo was
    # retried with std only, `rt::` stopped resolving, and every fix looked broken
    _core.set_core(make_doc_core())
    try:
        doc, code = run(tmp_path, "x + 1")
    finally:
        _core.set_core(None)
    assert code == 4 and doc["status"] == "failed", doc["reason"]
    (bad,) = doc["verification"]["tests"]["failed"]
    assert bad["test"] == "m000::tests::doubles" and "left == right" in bad["message"]
