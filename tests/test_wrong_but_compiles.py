"""The "wrong but compiles" corpus: it must stay runnable, correct and translatable.

Each module under tests/data/wrong_but_compiles/ holds small typed functions whose naive translation
compiles yet misbehaves; cases.json holds inputs and the outputs CPython really produces. These
tests keep the corpus honest (so it cannot rot) and are the hook for the equivalence rung.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests.conftest import run_cli

CORPUS = Path(__file__).parent / "data" / "wrong_but_compiles"
CASES: dict[str, dict[str, list[dict[str, Any]]]] = json.loads(
    (CORPUS / "cases.json").read_text(encoding="utf-8")
)
MODULES = sorted(p.stem for p in CORPUS.glob("*.py"))
FUNCTIONS = [(m, f) for m in MODULES for f in CASES.get(m, {})]


def load(name: str) -> ModuleType:
    """Import a corpus module under a unique private name, without touching sys.modules."""
    spec = importlib.util.spec_from_file_location(
        f"_wrong_but_compiles_{name}", CORPUS / f"{name}.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def canonical(value: Any) -> str:
    """One text form that tells int from float from bool and keeps dict order."""
    return json.dumps(value, ensure_ascii=True)


def run_case(fn: Any, case: dict[str, Any]) -> Any:
    """Run one case on fresh copies of its arguments; an exception becomes {"raises": name}."""
    args, kwargs = json.loads(json.dumps(case["args"])), json.loads(json.dumps(case["kwargs"]))
    try:
        return json.loads(json.dumps(fn(*args, **kwargs)))
    except Exception as exc:
        return {"raises": type(exc).__name__}


# --- (1) the corpus is self-consistent --------------------------------------------------------------


def test_corpus_and_cases_list_the_same_modules():
    assert MODULES, "no corpus modules found"
    assert sorted(CASES) == MODULES


@pytest.mark.parametrize("name", MODULES)
def test_module_is_plain_stdlib_python_with_no_import_time_effects(name):
    tree = ast.parse((CORPUS / f"{name}.py").read_text(encoding="utf-8"))
    docstring = ast.get_docstring(tree) or ""
    assert docstring.startswith("Trap:"), "state the trap in the module docstring"
    for node in tree.body[1:]:
        assert isinstance(node, ast.FunctionDef | ast.Import | ast.ImportFrom), ast.dump(node)[:80]
        if isinstance(node, ast.Import):
            assert all(a.name.split(".")[0] in sys.stdlib_module_names for a in node.names)
        if isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] in sys.stdlib_module_names


@pytest.mark.parametrize("name", MODULES)
def test_every_public_function_has_cases_and_every_case_has_a_function(name):
    module = load(name)
    public = {
        n
        for n, v in vars(module).items()
        if callable(v)
        and getattr(v, "__module__", None) == module.__name__
        and not n.startswith("_")
    }
    assert set(CASES[name]) == public
    for fn, cases in CASES[name].items():
        assert cases, f"{name}.{fn} has no cases"
        for case in cases:
            assert set(case) == {"args", "kwargs", "expected"}, (name, fn, case)
            assert isinstance(case["args"], list) and isinstance(case["kwargs"], dict)


@pytest.mark.parametrize(("name", "fn"), FUNCTIONS, ids=[f"{m}.{f}" for m, f in FUNCTIONS])
def test_cases_reproduce_under_cpython(name, fn):
    function = getattr(load(name), fn)
    for case in CASES[name][fn]:
        actual = run_case(function, case)
        assert canonical(actual) == canonical(case["expected"]), (
            f"{name}.{fn}(*{case['args']}, **{case['kwargs']})"
        )


def test_the_corpus_covers_both_values_and_exceptions():
    cases = [c for fns in CASES.values() for cs in fns.values() for c in cs]
    raising = [c for c in cases if isinstance(c["expected"], dict) and "raises" in c["expected"]]
    assert len(cases) > 300 and len(raising) > 20
    assert {c["expected"]["raises"] for c in raising} >= {
        "ZeroDivisionError",
        "ValueError",
        "IndexError",
        "KeyError",
        "OverflowError",
        "UnboundLocalError",
    }
    assert any(c["kwargs"] for c in cases), "kwargs must be exercised"


# --- (2) the whole directory goes through translate --------------------------------------------------


def test_translate_runs_over_the_whole_corpus_without_crashing(schema_check):
    r = run_cli("translate", str(CORPUS), "--json", "--quiet")
    doc = r.json  # exactly one JSON document
    assert r.code in {0, 1}, r.err
    schema_check("translate", doc)
    assert "error" not in doc
    assert len(doc["files"]) == len(MODULES)
    for entry in doc["files"]:
        assert entry["status"] != "internal_error", (entry["file"], entry["error"])
        assert entry["error"] is None, (entry["file"], entry["error"])
    assert doc["summary"]["functions_total"] >= sum(len(CASES[m]) for m in MODULES)


# --- (3) hook for the equivalence rung ---------------------------------------------------------------

HAS_CORE = importlib.util.find_spec("python2rust.core") is not None


@pytest.mark.skipif(
    not HAS_CORE, reason="python2rust.core is absent: no real translation to compare"
)
@pytest.mark.xfail(strict=False, reason="equiv rung pending")
@pytest.mark.parametrize("name", MODULES)
def test_equivalence_rung(name):
    """Placeholder: once `verify --level equiv` exists, run it here over cases.json for `name`."""
    pytest.fail(f"equiv rung pending for {name}")
