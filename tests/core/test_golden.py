"""Golden tests: tests/data/<name>.py -> <name>.rs (set PY2RS_UPDATE_GOLDEN=1 to rewrite)."""

from __future__ import annotations

import pytest

from conftest import DATA, UPDATE, config_for
from python2rust.core import translate_source
from python2rust.core.diagnostics import DRIFT_CODES

CASES = sorted(p.stem for p in DATA.glob("*.py"))
# Constructs that must produce a TODO, and the codes that must be reported.
NEGATIVE = {
    "neg_with": {"PY2RS025"},
    "neg_class": {"PY2RS013"},
    "neg_model_methods": {"PY2RS013", "PY2RS018"},
    "neg_decorator": {"PY2RS014"},
    "neg_imports": {"PY2RS019"},  # unmapped imports surface at their use sites
    "neg_generator": {"PY2RS027"},
    "neg_scoping": {"PY2RS026", "PY2RS028"},
    "neg_unannotated": {"PY2RS006"},
    "neg_unknown_calls": {"PY2RS019"},
    "neg_match_class": {"PY2RS020"},
    "neg_star_args": {"PY2RS034"},
    "neg_for_else": {"PY2RS003"},
    "neg_aliasing": {"PY2RS040"},
    "neg_unknown_types": {"PY2RS005"},
    "neg_walrus_late": {"PY2RS021"},
    "neg_loop_leak": {"PY2RS039"},
    "neg_format_hex": {"PY2RS022"},
    "neg_mutable_default": {"PY2RS033"},
    "neg_literal_int": {"PY2RS017"},
    "neg_alias_stores": {"PY2RS040"},
    "neg_late_binding": {"PY2RS026"},
    "neg_frozen_assign": {"PY2RS018"},
    "neg_module_value": {"PY2RS032"},
    "neg_module_state": {"PY2RS032", "PY2RS004"},
    "pytest_dropped": {"PY2RS052", "PY2RS053"},
    "doctest_dropped": {"PY2RS052", "PY2RS053"},
    "neg_optional_narrowing": {"PY2RS019"},
    "schema_recursive": {"PY2RS048"},
    "hostile_unicode": {"PY2RS013"},
}


def _norm(text: str) -> str:
    return " ".join(text.split())


@pytest.mark.parametrize("name", CASES)
def test_golden(name: str, have_rustfmt: bool) -> None:
    if not have_rustfmt:
        pytest.skip("rustfmt not installed: goldens are rustfmt output")
    result = translate_source(
        (DATA / f"{name}.py").read_text(encoding="utf-8"), f"{name}.py", config_for(name)
    )
    golden = DATA / f"{name}.rs"
    if UPDATE or not golden.exists():
        golden.write_text(result.rust, encoding="utf-8")
    assert _norm(result.rust) == _norm(golden.read_text(encoding="utf-8")), f"{name}.rs differs"


@pytest.mark.parametrize("name", CASES)
def test_todo_expectations(name: str) -> None:
    result = translate_source(
        (DATA / f"{name}.py").read_text(encoding="utf-8"), f"{name}.py", config_for(name)
    )
    codes = {t.code for t in result.todos}
    if name in NEGATIVE:
        assert NEGATIVE[name] <= {d.code for d in result.diagnostics}, name
        assert result.todos, f"{name} must produce a TODO"
        todo_codes = {c for c in NEGATIVE[name] if c not in DRIFT_CODES}
        assert todo_codes <= codes or name in {"neg_try", "neg_unannotated"}, (name, codes)
    else:
        assert not result.todos, (
            f"{name}: unexpected TODOs {[(t.code, t.line) for t in result.todos]}"
        )
    for t in result.todos:  # every TODO is locatable in the output
        assert t.rust_line > 0 and t.python_snippet and t.id.startswith("t"), (name, t)
        line = result.rust.splitlines()[t.rust_line - 1]
        assert t.rust_context and ("todo!(" in line or f"python2rust {t.id} " in line), (name, t)
        assert f"python2rust {t.id} {t.code}:" in result.rust, (name, t)


def test_corpus_size() -> None:
    assert len(CASES) >= 40
