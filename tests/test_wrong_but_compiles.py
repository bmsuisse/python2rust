"""The "wrong but compiles" corpus: it must stay runnable, correct and translatable.

Each module under tests/data/wrong_but_compiles/ holds small typed functions whose naive translation
compiles yet misbehaves; cases.json holds inputs and the outputs CPython really produces. These
tests keep the corpus honest (so it cannot rot) and are the hook for the equivalence rung.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import shutil
import subprocess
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


# --- (3) the equivalence rung over the corpus, with the real core -----------------------------------

HAS_CORE = importlib.util.find_spec("python2rust.core") is not None
needs_equiv = pytest.mark.skipif(
    not HAS_CORE or shutil.which("cargo") is None,
    reason="needs the real translator core and cargo: nothing to compare otherwise",
)


@needs_equiv
@pytest.mark.skipif(shutil.which("cargo-clippy") is None, reason="needs clippy")
def test_nested_container_signatures_pass_clippy_and_equivalence(tmp_path, target_dir):
    source = tmp_path / "pairs.py"
    source.write_text(
        "def pair(left: list[str], right: list[int]) -> tuple[list[str], list[int]]:\n"
        "    return left, right\n\n"
        "def length(pair: tuple[list[str], list[int]]) -> int:\n"
        "    return len(pair[0])\n",
        encoding="utf-8",
    )
    result = run_cli(
        "verify", str(source), "--level", "equiv", "--run-python",
        "--equiv-inputs", "15", "--project", str(tmp_path), "--target-dir", target_dir, "--json",
    )  # fmt: skip
    functions = result.json["files"][0]["functions"]
    assert result.code == 0, functions
    assert {fn["function"] for fn in functions} == {"pair", "length"}
    for fn in functions:
        assert fn["rungs"]["clippy"] == "pass", fn
        assert fn["equiv"] == "passed" and fn["equiv_inputs"] >= 15, fn


PASSED, FAILED, NA = "passed", "failed", "not-applicable"
# A sample of the corpus, pinned exactly. The Rust harness compares exceptions and
# observable argument mutations, including shared list arguments.
EXPECTED: dict[str, dict[str, str]] = {
    "fib_tuple_swap": {
        "fib": PASSED, "swap_pair": PASSED, "rotate3": PASSED, "gcd": PASSED,
        "swap_in_list": PASSED, "index_then_store": PASSED,
    },
    "chained_comparison": {
        "in_range": PASSED, "all_equal": PASSED, "between_inclusive": PASSED,
        "mixed_directions": PASSED, "not_equal_chain": PASSED, "float_chain": PASSED,
        "evaluated_once": NA, "short_circuits": NA,
    },
    "unicode_slicing": {
        "length": PASSED, "utf8_length": PASSED, "slice_chars": PASSED, "reverse": PASSED,
        "first_n": PASSED, "upper": PASSED, "lower": PASSED, "code_points": PASSED,
        "is_alpha": PASSED, "char_at": PASSED, "truncate_with_ellipsis": PASSED,
    },
    "negative_index": {
        "slice_of": PASSED, "str_slice": PASSED, "last": PASSED, "get": PASSED, "tail": PASSED,
        "head": PASSED, "rotate": PASSED, "step_slice": NA, "pop_last": NA, "insert_at": PASSED,
    },
}  # fmt: skip
EQUIV_CONFIG = '[equivalence]\nbigint = "report"\n'


@pytest.fixture(scope="module")
def equiv_runs(tmp_path_factory, target_dir):
    root = tmp_path_factory.mktemp("wbc-equiv")
    cfg = root / "python2rust.toml"
    cfg.write_text(EQUIV_CONFIG, encoding="utf-8")
    runs: dict[str, dict[str, Any]] = {}

    def run(name: str) -> dict[str, Any]:
        if name not in runs:
            proc = subprocess.run(
                [sys.executable, "-m", "python2rust", "verify", str(CORPUS / f"{name}.py"),
                 "--level", "equiv", "--run-python", "--equiv-inputs", "15", "--equiv-timeout", "1", "--json", "-q",
                 "--config", str(cfg), "--project", str(root)],
                capture_output=True, text=True, timeout=900, cwd=root,
                env={**os.environ, "PYTHON2RUST_NO_DEFAULT_DEPS": "1", "PYTHON2RUST_TARGET_DIR": target_dir},
            )  # fmt: skip
            assert proc.stdout, proc.stderr
            runs[name] = json.loads(proc.stdout)
            runs[name]["_exit"] = proc.returncode
        return runs[name]

    return run


@needs_equiv
@pytest.mark.parametrize("name", EXPECTED)
def test_equivalence_rung_verdicts_are_pinned(name, equiv_runs):
    doc = equiv_runs(name)
    fns = {f["function"]: f for f in doc["files"][0]["functions"] if f["kind"] == "function"}
    got = {n: f.get("equiv") for n, f in fns.items()}
    assert got == EXPECTED[name], got
    for n, f in fns.items():
        cx = f.get("equiv_counterexample")
        if got[n] == FAILED:
            assert cx and cx["args"] is not None and cx["python"] and cx["rust"], (n, cx)
            assert f["equiv_reason"], n
        else:
            assert not cx, (n, cx)
        if got[n] == NA:
            assert f["equiv_reason"], n  # a missing verdict always says why


@needs_equiv
def test_unverified_signatures_are_not_counted_as_equivalent(equiv_runs):
    doc = equiv_runs("negative_index")
    summary = doc["summary"]
    assert summary["functions_equiv_failed"] == 0
    assert summary["functions_equiv_not_applicable"] == 2
    assert summary["equivalent_by_rules"] == summary["functionally_equivalent"] == 8
