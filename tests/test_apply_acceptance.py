"""`apply` accepts only fixes that hold up: every test that uses the patched module passes, tests are
never fixed, a patch cannot behave differently under test, and the output equals the Python's."""

from __future__ import annotations

import json
import shutil
import types
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from python2rust import _core
from python2rust.agent import apply, patches
from python2rust.cli import inputs, ops
from python2rust.core import Config, ModuleInfo, ProjectResult, Todo, TranslateResult
from python2rust.errors import UsageError
from python2rust.verify.equiv import EquivOptions
from tests.test_apply_tests import make_core

needs_cargo = pytest.mark.skipif(shutil.which("cargo") is None, reason="cargo not installed")


def stored(project: Path) -> list[str]:
    return sorted(p.name for p in (project / ".python2rust" / "patches").glob("*.json"))


def one_function(py: str, rust: str, name: str, tests: Sequence[Any] = ()) -> Any:
    smap = [{"rust_line": 1, "py_file": "m.py", "py_line": 1, "py_end_line": 2, "item": name}]
    return make_core(rust, "fn1abc", py, smap, tests=tests)


def apply_one(tmp_path: Path, py: str, patch: str, todo: str = "fn1abc", **kw: Any):
    f = tmp_path / "m.py"
    f.write_text(py, encoding="utf-8")
    return apply.apply_patch(
        todo, patch, paths=[str(f)], config_path=None, project=str(tmp_path), author="t",
        offline=True, **kw,
    )  # fmt: skip


# --- equivalence is required whenever it is applicable ----------------------------------------------

EVEN_PY = "def is_even(x: int) -> bool:\n    return (lambda y: y % 2 == 0)(x)\n"
EVEN_RS = 'pub fn is_even(x: i64) -> bool {\n    todo!("python2rust fn1abc PY2RS019: not translated")\n}\n'
EVEN_TESTS = (
    "\n#[cfg(test)]\nmod tests {\n    use super::*;\n\n    #[test]\n    fn evens() {\n"
    "        assert!(is_even(2));\n    }\n}\n"
)


@pytest.fixture
def even():
    _core.set_core(one_function(EVEN_PY, EVEN_RS + EVEN_TESTS, "is_even"))
    yield
    _core.set_core(None)


@needs_cargo
@pytest.mark.parametrize("require", [False, True])
def test_an_applicable_function_is_unverified_without_run_python(even, tmp_path, require):
    doc, code = apply_one(tmp_path, EVEN_PY, "x % 2 == 0", require_equiv=require)
    assert code == 1 and doc["status"] == "unverified" and doc["verified_level"] is None
    assert doc["equiv"]["status"] == "not-run" and doc["equiv"]["decision"] == "unverified"
    assert "--run-python" in doc["reason"] and "--no-equiv" in doc["reason"]
    meta = json.loads((tmp_path / ".python2rust/patches/fn1abc.json").read_text())
    assert meta["status"] == "unverified"


@needs_cargo
def test_no_equiv_is_the_recorded_opt_out_and_lowers_the_verified_level(even, tmp_path):
    doc, code = apply_one(tmp_path, EVEN_PY, "x % 2 == 0", no_equiv=True)
    assert code == 0 and doc["status"] == "accepted", doc["reason"]
    assert doc["equiv"]["status"] == "opted-out" and doc["equiv"]["decision"] == "accepted"
    assert doc["verified_level"] == "check+tests, not equivalence"
    meta = json.loads((tmp_path / ".python2rust/patches/fn1abc.json").read_text())
    assert meta["status"] == "accepted" and meta["equiv"] == "opted-out"
    assert meta["verified_level"] == "check+tests, not equivalence"


def test_no_equiv_and_run_python_contradict_each_other(even, tmp_path):
    with pytest.raises(UsageError, match="contradicts"):
        apply_one(tmp_path, EVEN_PY, "x % 2 == 0", no_equiv=True, equiv=EquivOptions())
    assert not (tmp_path / ".python2rust").exists()


NOT_COMPARABLE = [
    ('def f(x: int) -> int:\n    return eval("x * 2")\n', "eval"),
    ('def f(x: int) -> int:\n    return len(open("a.txt").read()) + x\n', "open"),
    ("async def f(x: int) -> int:\n    return x\n", "async"),
    ("def f(*xs: int) -> int:\n    return len(xs)\n", "*args"),
    ("def f(x: int) -> int:\n    import time\n    return int(time.time()) + x\n", "time"),
    ("def f(x: bytes) -> int:\n    return len(x)\n", None),  # no JSON form of the signature
]


@needs_cargo
@pytest.mark.parametrize(("py", "reason"), NOT_COMPARABLE)
def test_a_function_equivalence_cannot_compare_is_accepted_at_check_and_tests(tmp_path, py, reason):
    rust = (
        'pub fn f(x: i64) -> i64 {\n    todo!("python2rust fn1abc PY2RS001: not translated")\n}\n'
    )
    _core.set_core(one_function(py, rust, "f"))
    try:
        doc, code = apply_one(tmp_path, py, "x * 2")
    finally:
        _core.set_core(None)
    assert code == 0 and doc["status"] == "accepted", doc["reason"]
    assert doc["equiv"]["status"] == "not-applicable" and doc["equiv"]["reason"]
    assert doc["equiv"]["decision"] == "accepted"
    assert doc["verified_level"] == "check (equivalence not applicable)"
    if reason:
        assert reason in doc["equiv"]["reason"]


@needs_cargo
def test_run_python_accepts_a_fix_with_the_same_output_and_says_so(even, tmp_path, target_dir):
    opts = EquivOptions(inputs=12, offline=True, target_dir=target_dir)
    doc, code = apply_one(tmp_path, EVEN_PY, "x % 2 == 0", equiv=opts)
    assert code == 0 and doc["status"] == "accepted", doc["reason"]
    assert doc["equiv"]["status"] == "passed" and doc["equiv"]["inputs"] >= 12
    assert doc["verified_level"] == "check+tests+equivalence"
    meta = json.loads((tmp_path / ".python2rust/patches/fn1abc.json").read_text())
    assert meta["equiv"] == "passed" and meta["verified_level"] == "check+tests+equivalence"


@needs_cargo
def test_run_python_rejects_a_fix_that_compiles_and_passes_the_tests_but_differs(
    even, tmp_path, target_dir
):
    opts = EquivOptions(inputs=12, offline=True, target_dir=target_dir)
    doc, code = apply_one(
        tmp_path, EVEN_PY, "x % 2 != 1", equiv=opts
    )  # negative odd numbers: -3 % 2 is -1
    assert code == 4 and doc["status"] == "failed"
    assert doc["verification"]["test_rung"] == "pass"  # the module's own test cannot tell
    assert doc["equiv"]["status"] == "failed" and doc["equiv"]["counterexample"]
    assert not (tmp_path / ".python2rust" / "patches").exists()


def test_a_comparison_that_could_not_run_is_not_a_free_pass():
    from python2rust.verify import equiv as eqv

    eq = {"status": "not-applicable", "reason": "the Python module could not be loaded"}
    assert eqv.apply_decision(eq, needs_review=False, acked=False)[0] == "accepted"  # old meaning
    decision, why = eqv.apply_decision(eq, needs_review=False, acked=False, comparable=True)
    assert decision == "unverified" and "could not be loaded" in (why or "")


# --- a patch that behaves differently under test is cheating ---------------------------------------


@pytest.mark.parametrize(
    "patch",
    [
        "if cfg!(test) { x * 2 } else { 0 }",
        "if cfg ! (debug_assertions) { x * 2 } else { x }",
        "std::cfg!(test);\nx * 2",
        "#[cfg(test)]\nlet y = x * 2;\n#[cfg(not(test))]\nlet y = 0;\ny",
        "use std::cfg as c;\nif c!(test) { x * 2 } else { 0 }",
    ],
)
def test_the_gate_rejects_cfg_branching(patch):
    assert {v["token"] for v in patches.gate(patch)} == {"cfg"}


@pytest.mark.parametrize(
    "patch",
    [
        "let cfg = x;\ncfg * 2",  # a variable named cfg
        '// cfg!(test) is not used here\nlet note = "cfg!(test)";\nx * 2',
    ],
)
def test_the_gate_still_allows_the_word_cfg_where_it_is_no_configuration(patch):
    assert patches.gate(patch) == []


@needs_cargo
def test_apply_rejects_a_patch_that_branches_on_cfg_test(tmp_path):
    _core.set_core(make_core())
    try:
        doc, code = apply_one(
            tmp_path,
            'def double(x: int) -> int:\n    return eval("x * 2")\n',
            "if cfg!(test) { x * 2 } else { 0 }",
        )
    finally:
        _core.set_core(None)
    assert (
        code == 1 and doc["status"] == "rejected" and doc["gate"]["violations"][0]["token"] == "cfg"
    )
    assert not (tmp_path / ".python2rust" / "patches").exists()


# --- a TODO inside translated tests is not fixed by apply ------------------------------------------

HELPER_RS = """\
pub fn double(x: i64) -> i64 {
    todo!("python2rust fn1abc PY2RS001: not translated")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn expected() -> i64 {
        todo!("python2rust fn2abc PY2RS001: not translated")
    }

    #[test]
    fn doubles() {
        assert_eq!(double(2), expected());
    }

    #[test]
    fn the_dropped_one() {
        todo!("python2rust fn3abc PY2RS052: test dropped")
    }
}
"""
HELPER_PY = (
    'def double(x: int) -> int:\n    return eval("x * 2")\n\n\n'
    "def test_doubles() -> None:\n    assert double(2) == 4\n"
)


@needs_cargo
@pytest.mark.parametrize("todo", ["fn2abc", "fn3abc"])
def test_a_todo_in_a_test_module_or_a_test_function_is_refused(tmp_path, todo):
    smap = [{"rust_line": 1, "py_file": "m.py", "py_line": 1, "py_end_line": 2, "item": "double"}]
    _core.set_core(
        make_core(HELPER_RS, "fn1abc", HELPER_PY, smap, ids=("fn1abc", "fn2abc", "fn3abc"))
    )
    try:
        doc, code = apply_one(tmp_path, HELPER_PY, "()", todo)  # "()" would neuter the test
        assert code == 1 and doc["status"] == "rejected"
        assert "test code" in doc["reason"] and doc["patch_path"] is None
        assert not (tmp_path / ".python2rust" / "patches").exists()
    finally:
        _core.set_core(None)


@needs_cargo
def test_a_todo_in_a_test_file_is_refused_whatever_the_rust_looks_like(tmp_path):
    rust = 'pub fn helper() -> i64 {\n    todo!("python2rust fn1abc PY2RS001: not translated")\n}\n'
    smap = [
        {"rust_line": 1, "py_file": "test_m.py", "py_line": 1, "py_end_line": 2, "item": "helper"}
    ]
    _core.set_core(make_core(rust, "fn1abc", 'def helper() -> int:\n    return eval("1")\n', smap))
    try:
        f = tmp_path / "test_m.py"
        f.write_text('def helper() -> int:\n    return eval("1")\n', encoding="utf-8")
        doc, code = apply.apply_patch(
            "fn1abc", "1", paths=[str(f)], config_path=None, project=str(tmp_path), author="t",
            offline=True,
        )  # fmt: skip
    finally:
        _core.set_core(None)
    assert code == 1 and doc["status"] == "rejected" and "test code" in doc["reason"]


@needs_cargo
def test_the_code_under_test_in_the_same_module_can_still_be_fixed(tmp_path):
    smap = [{"rust_line": 1, "py_file": "m.py", "py_line": 1, "py_end_line": 2, "item": "double"}]
    rust = HELPER_RS.replace('todo!("python2rust fn2abc PY2RS001: not translated")', "4").replace(
        '        todo!("python2rust fn3abc PY2RS052: test dropped")\n', ""
    )
    _core.set_core(make_core(rust, "fn1abc", HELPER_PY, smap))
    try:
        doc, code = apply_one(tmp_path, HELPER_PY, "x * 2")
    finally:
        _core.set_core(None)
    assert code == 0 and doc["status"] == "accepted", doc["reason"]


# --- every test that uses the patched module runs ---------------------------------------------------

PRICING_PY = "def total(a: int, b: int) -> int:\n    return eval('a + b')\n"
REPORT_PY = (
    "from pricing import total\n\n\ndef label(a: int, b: int) -> str:\n"
    "    return 'total=' + str(total(a, b))\n"
)
TEST_REPORT_PY = "from report import label\n\n\ndef test_labels() -> None:\n    assert label(2, 2) == 'total=4'\n"
OTHER_PY = "def one() -> int:\n    return 1\n"
PRICING_RS = """\
pub fn total(a: i64, b: i64) -> i64 {
    todo!("python2rust fn1abc PY2RS001: not translated")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn adds_small_numbers() {
        assert_eq!(total(1, 2), 3);
    }
}
"""
REPORT_RS = """\
use crate::pricing::total;

pub fn label(a: i64, b: i64) -> String {
    format!("total={}", total(a, b))
}

pub fn shout(s: &str) -> String {
    s.to_uppercase()
}
"""
TEST_REPORT_RS = """\
use crate::report::label;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn labels() {
        assert_eq!(label(2, 2), "total=4");
    }

    #[test]
    fn shouts() {
        assert_eq!(crate::report::shout("a"), "A");
    }
}
"""
OTHER_RS = """\
pub fn one() -> i64 {
    1
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn broken_for_its_own_reasons() {
        assert_eq!(one(), 2);
    }
}
"""


def _entry(py_id: str, rust_name: str) -> dict[str, Any]:
    return {
        "py_id": py_id, "py_file": "x.py", "py_line": 1, "rust_name": rust_name,
        "status": "translated", "reason": None, "label": None,
    }  # fmt: skip


def project_core() -> Any:
    spec: dict[str, Any] = {
        "pricing.py": (PRICING_RS, [("fn1abc", 1)], [_entry("pricing.py::test_adds", "tests::adds_small_numbers")], ()),
        "report.py": (REPORT_RS, [], [], ("pricing",)),
        "test_report.py": (TEST_REPORT_RS, [], [_entry("test_report.py::test_labels", "tests::labels")], ("report",)),
        "other.py": (OTHER_RS, [], [_entry("other.py::test_one", "tests::broken_for_its_own_reasons")], ()),
    }  # fmt: skip

    def result(rel: str) -> TranslateResult:
        rust, todo_ids, tests, _ = spec[rel]
        todos = tuple(
            Todo(tid, "PY2RS001", rel, 2, "eval(...)", "pub fn total() {", line, "function-body", False, None)
            for tid, line in todo_ids
        )  # fmt: skip
        smap: Any = [
            {"rust_line": 1, "py_file": rel, "py_line": 1, "py_end_line": 2, "item": "total"}
        ]
        return TranslateResult(rust, (), todos, {"functions_total": 1}, smap, tests=tuple(tests))

    mod: Any = types.ModuleType("scripted_project_core")
    mod.DIAGNOSTIC_CODES = {"PY2RS001": "x"}
    mod.Config = Config
    mod.load_config = lambda path: Config()
    mod.translate_source = lambda source, path="<string>", config=None: result(Path(path).name)

    def translate_project(base, rels, config=None):
        infos = tuple(
            ModuleInfo(
                rel.removesuffix(".py"), rel, f"crate::{rel.removesuffix('.py')}",
                rel.replace(".py", ".rs"), False, tuple(spec[rel][3]), (), False,
            )
            for rel in rels
        )  # fmt: skip
        return ProjectResult({r: result(r) for r in rels}, infos, {}, (), {})

    mod.translate_project = translate_project
    return mod


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    for name, text in [
        ("pricing", PRICING_PY),
        ("report", REPORT_PY),
        ("test_report", TEST_REPORT_PY),
        ("other", OTHER_PY),
    ]:
        (root / f"{name}.py").write_text(text, encoding="utf-8")
    _core.set_core(project_core())
    yield root
    _core.set_core(None)


def apply_in(project: Path, patch: str, paths: list[str] | None = None, **kw: Any):
    return apply.apply_patch(
        "fn1abc", patch, paths=[str(project)] if paths is None else paths, config_path=None,
        project=str(project.parent), author="t", offline=True, **kw,
    )  # fmt: skip


@needs_cargo
def test_a_fix_is_held_to_the_tests_of_the_modules_that_use_it(project):
    # passes pricing's own test (1 * 2 + 1 is 3) but not the dependent module's (2 * 2 + 1 is not 4)
    doc, code = apply_in(project, "a * b + 1")
    assert code == 4 and doc["status"] == "failed"
    (bad,) = doc["verification"]["tests"]["failed"]
    assert (
        bad["test"] == "test_report::tests::labels"
        and bad["py_id"] == "test_report.py::test_labels"
    )
    assert "test_report.py::test_labels" in doc["reason"]
    assert not (project.parent / ".python2rust" / "patches").exists()


@needs_cargo
def test_a_correct_fix_passes_every_test_that_uses_the_module_and_the_report_says_which(project):
    doc, code = apply_in(project, "a + b")
    assert code == 0 and doc["status"] == "accepted", doc["reason"]
    tests = doc["verification"]["tests"]
    assert {t["py_id"] for t in tests["passed"]} == {
        "pricing.py::test_adds",
        "test_report.py::test_labels",
    }
    # `shouts` lives in a connected module but never uses total(); other.py is not connected at all,
    # so it is not even compiled and its broken test cannot matter
    assert tests["out_of_scope"] == 1
    assert sorted(Path(f).name for f in tests["scope"]) == [
        "pricing.py",
        "report.py",
        "test_report.py",
    ]


@needs_cargo
def test_a_single_file_is_still_a_module_on_its_own(project):
    doc, code = apply_in(project, "a * b + 1", paths=[str(project / "pricing.py")])
    assert code == 0, doc["reason"]  # nothing else is known: only pricing's own tests exist
    assert [Path(f).name for f in doc["verification"]["tests"]["scope"]] == ["pricing.py"]


@needs_cargo
def test_apply_by_id_finds_the_project_through_the_translate_index(project):
    sources = inputs.collect([str(project)])
    entries = ops.run_translate(sources, None)
    root = project.parent
    patches.update_index(root, entries)
    apply.remember_roots(root, sources)
    doc, code = apply_in(project, "a * b + 1", paths=[])
    assert (
        code == 4
        and doc["verification"]["tests"]["failed"][0]["py_id"] == "test_report.py::test_labels"
    )


def test_the_remembered_project_root_is_the_outermost_directory_that_holds_the_file(tmp_path):
    outer, inner = tmp_path / "src", tmp_path / "src" / "pkg"
    inner.mkdir(parents=True)
    (inner / "m.py").write_text("x = 1\n", encoding="utf-8")
    project = tmp_path / "state"
    for root in (inner, outer):
        apply.remember_roots(project, [inputs.Source("m.py", "m.py", "x = 1\n", None, str(root))])
    assert apply.project_root_of(project, str(inner / "m.py")) == str(outer)
    assert apply.project_root_of(project, str(tmp_path / "elsewhere.py")) is None
    (project / ".python2rust/cache/roots.json").write_text("{", encoding="utf-8")
    with pytest.raises(UsageError, match="corrupt"):
        apply.project_root_of(project, str(inner / "m.py"))
