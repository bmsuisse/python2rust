"""`functions_clean` / `models_clean` never include anything with dropped or unenforced behaviour."""

from __future__ import annotations

import pytest
from conftest import DATA, config_for

from python2rust.core import Config, translate_source
from python2rust.core.diagnostics import UNENFORCED

MODEL = (
    "from pydantic import BaseModel, ConfigDict, Field, field_validator\n\n\nclass A(BaseModel):\n"
)

# source, expected (models_clean, models_total)
CASES = {
    "plain": (MODEL + "    name: str\n    note: str | None = None\n", (1, 1)),
    "enforced_constraints": (MODEL + "    n: int = Field(1, ge=0, le=9)\n", (1, 1)),
    "unbounded_int": (MODEL + "    n: int = 1\n", (0, 1)),
    "any_field": (
        "from typing import Any\n" + MODEL + "    extra: Any = None\n",
        (0, 1),
    ),
    "unknown_config": (
        MODEL + "    model_config = ConfigDict(validate_assignment=True)\n    s: str\n",
        (0, 1),
    ),
    "unknown_field_option": (MODEL + "    s: str = Field('x', discriminator='k')\n", (0, 1)),
    "validator": (
        MODEL
        + "    s: str\n\n    @field_validator('s')\n    def check(cls, v: str) -> str:\n        return v\n",
        (0, 1),
    ),
    "annotated_validator": (
        "from typing import Annotated\nfrom pydantic import AfterValidator\n"
        + MODEL
        + "    s: Annotated[str, AfterValidator(str.upper)]\n",
        (0, 1),
    ),
    "dict_constraint": (
        MODEL + "    d: dict[str, str] = Field(default_factory=dict, max_length=2)\n",
        (0, 1),
    ),
    "int_or_float": (MODEL + "    v: int | float = 1\n", (0, 1)),
    "int_map": (MODEL + "    d: dict[str, int]\n", (0, 1)),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_model_cleanliness(name: str) -> None:
    source, (clean, total) = CASES[name]
    result = translate_source(source, "m.py")
    assert (result.stats["models_clean"], result.stats["models_total"]) == (clean, total), [
        (d.code, d.message) for d in result.diagnostics
    ]
    if clean < total:  # never silent: there is a TODO or a drift entry saying why
        assert result.todos or any(d.code in UNENFORCED for d in result.diagnostics)


def test_i64_waiver_counts_unbounded_ints_as_clean() -> None:
    source = CASES["unbounded_int"][0]
    result = translate_source(source, "m.py", Config(i64_models=True))
    assert result.stats["models_clean"] == 1 and "PY2RS056" not in {
        d.code for d in result.diagnostics
    }


def test_annotated_validator_alias_is_a_todo_where_it_is_defined() -> None:
    source = (
        "from typing import Annotated\nfrom pydantic import AfterValidator\n\n\n"
        "def _check(v: str) -> str:\n    return v\n\n\nUrl = Annotated[str, AfterValidator(_check)]\n"
    )
    result = translate_source(source, "m.py")
    assert [t.code for t in result.todos] == ["PY2RS018"]


def test_constructing_a_constrained_model_is_not_translated_silently() -> None:
    source = (
        MODEL + "    n: int = Field(1, ge=0, le=9)\n\n\ndef f() -> int:\n    return A(n=50).n\n"
    )
    result = translate_source(source, "m.py")
    assert [t.code for t in result.todos] == ["PY2RS017"] and result.stats["functions_clean"] == 0


def test_corpus_never_counts_unenforced_items_as_clean() -> None:
    for path in sorted(DATA.glob("*.py")):
        result = translate_source(
            path.read_text(encoding="utf-8"), path.name, config_for(path.stem)
        )
        if any(d.code in UNENFORCED for d in result.diagnostics):
            clean = result.stats["models_clean"] + result.stats["functions_clean"]
            total = result.stats["models_total"] + result.stats["functions_total"]
            assert clean < total, path.name


def test_aliases_serialise_by_field_name_unless_the_profile_is_fastapi() -> None:
    source = MODEL + "    shown: str = Field('x', alias='Shown')\n"
    default = translate_source(source, "m.py").rust
    assert 'rename(deserialize = "Shown")' in default
    assert (
        'rename = "Shown"'
        in translate_source(source, "m.py", Config(profile="fastapi", schema="none")).rust
    )


BASE_IMPORT = (
    "from app.base import StrictModel\n\n\nclass Patch(StrictModel):\n    name: str | None = None\n"
)


def test_external_model_base_from_config() -> None:
    config = Config(
        model_bases={"app.base.StrictModel": {"extra": "forbid", "str_strip_whitespace": True}}
    )
    result = translate_source(BASE_IMPORT, "m.py", config)
    assert not result.todos and "pub struct Patch" in result.rust
    assert "deny_unknown_fields" in result.rust and "Rule::Strip" in result.rust
    without = translate_source(BASE_IMPORT, "m.py")
    assert without.todos and "pub struct Patch" not in without.rust  # unknown base: not guessed


def test_unmapped_import_is_a_diagnostic_not_a_dummy_function() -> None:
    source = "from itertools import islice\n\n\ndef head(xs: list[int]) -> list[int]:\n    return list(islice(xs, 2))\n"
    result = translate_source(source, "m.py")
    assert [t.code for t in result.todos] == ["PY2RS019"]  # the use site, not the import
    assert any(d.code == "PY2RS010" for d in result.diagnostics)
    assert "// python2rust PY2RS010: import itertools.islice" in result.rust
    assert "py2rs_todo" not in result.rust


def test_decimal_literal_default_is_its_string_form_and_not_counted_clean() -> None:
    source = "from decimal import Decimal\n" + MODEL + "    amount: Decimal = Decimal(0)\n"
    result = translate_source(source, "m.py")
    assert not result.todos and '"0".to_string()' in result.rust
    assert result.stats["models_clean"] == 0  # accepted input formats differ: drift, not clean


def test_untranslated_module_statements_are_reached_by_the_entry_point() -> None:
    """A TODO that nothing calls would let the program run as if the statement was not there."""
    rust = translate_source('LIMIT = len(str(print("x")))\n\nprint("y")\n', "m.py").rust
    run = rust[rust.index("pub fn py2rs_run") :]
    assert "py2rs_todo_t" in run.split("\n}\n")[0] and 'println!("{}", "y")' in run
    assert "pub fn py2rs_module_init" in rust and "pub fn py2rs_main" in rust


def test_decorated_function_reaches_its_todo_when_called() -> None:
    source = "import functools\n\n\n@functools.lru_cache(maxsize=None)\ndef f(n: int) -> int:\n    return n\n"
    rust = translate_source(source, "m.py").rust
    body = rust[rust.index("pub fn f(") :]
    assert body.index("todo!(") < body.index("n\n") and "PY2RS014" in body


def test_subclass_of_a_model_with_a_validator_is_not_clean() -> None:
    source = (
        MODEL
        + "    s: str = 'a'\n\n    @field_validator('s')\n    @classmethod\n    def up(cls, v: str) -> str:\n        return v\n\n\n"
        + "class Sub(A):\n    extra: str = 'e'\n"
    )
    result = translate_source(source, "m.py")
    assert result.stats["models_total"] == 2 and result.stats["models_clean"] == 0
    assert any(d.code == "PY2RS018" and "inherits" in d.message for d in result.diagnostics)


def test_subclass_of_a_drifting_model_is_not_clean() -> None:
    source = MODEL + "    n: int = 1\n\n\nclass Sub(A):\n    extra: str = 'e'\n"
    assert translate_source(source, "m.py").stats["models_clean"] == 0
    assert translate_source(source, "m.py", Config(i64_models=True)).stats["models_clean"] == 2


def test_frozen_models_only_fail_where_they_are_assigned() -> None:
    result = translate_source((DATA / "neg_frozen_assign.py").read_text(), "m.py")
    assert [t.code for t in result.todos] == ["PY2RS018", "PY2RS018"]
    assert result.stats["functions_clean"] == 1  # `reading` is fine


def test_unmapped_program_has_no_skipped_statement() -> None:
    """Imports that are not mapped, a dropped decorator and sys.exit: nothing is silently skipped."""
    result = translate_source((DATA / "untranslatable" / "unmapped.py").read_text(), "m.py")
    rust = result.rust
    assert "pub fn py2rs_run" in rust and "main();" in rust  # the call is not dropped
    cached = rust[rust.index("pub fn cached(") :].split("\n}\n")[0]
    assert cached.lstrip().index("todo!(") < cached.index("computing")  # reached before the body
    assert result.stats["functions_clean"] < result.stats["functions_total"]


def test_int_range_is_reported_apart_from_the_other_unenforced_behaviour() -> None:
    plain = translate_source(CASES["unbounded_int"][0], "m.py").stats
    assert (plain["models_clean"], plain["models_clean_modulo_int_range"]) == (0, 1)
    validator = translate_source(CASES["validator"][0], "m.py").stats
    assert (validator["models_clean"], validator["models_clean_modulo_int_range"]) == (0, 0)
    assert translate_source(CASES["plain"][0], "m.py").stats["models_clean_modulo_int_range"] == 1


def test_functions_are_not_tainted_by_a_models_int_range() -> None:
    source = MODEL + "    n: int = 1\n\n\ndef f(a: A) -> int:\n    return a.n\n"
    stats = translate_source(source, "m.py").stats
    assert stats["functions_clean"] == 1 and stats["models_clean"] == 0


def test_a_function_that_uses_an_item_with_a_todo_is_not_clean() -> None:
    source = (
        "class NotFound(Exception):\n    def __init__(self, key: str) -> None:\n"
        "        super().__init__(key)\n\n\ndef find(k: str) -> int:\n"
        "    if k == 'x':\n        raise NotFound(k)\n    return 1\n\n\n"
        "def caller() -> int:\n    return find('a')\n\n\ndef unrelated() -> int:\n    return 3\n"
    )
    stats = translate_source(source, "m.py").stats
    assert stats["functions_clean"] == 1  # only `unrelated`; find and caller use the broken class


def test_lambda_over_a_comprehension_variable_is_a_todo() -> None:
    source = "def f(n: int) -> list[int]:\n    fs = [lambda: i for i in range(n)]\n    return [g() for g in fs]\n"
    assert "PY2RS026" in [t.code for t in translate_source(source, "m.py").todos]


def test_reassigned_and_mutated_module_values_are_todos() -> None:
    source = "LIMIT: int = 10\n\n\ndef lim() -> int:\n    return LIMIT\n\n\nLIMIT = 20\n"
    result = translate_source(source, "m.py")
    assert any(t.code == "PY2RS032" for t in result.todos) and result.stats["functions_clean"] == 0
    names = 'NAMES: list[str] = ["a"]\nNAMES.append("b")\n\n\ndef count() -> int:\n    return len(NAMES)\n'
    assert not translate_source(
        names, "m.py"
    ).todos  # an object at module level is one shared handle


def test_wire_struct_names_do_not_collide_with_user_models() -> None:
    source = (
        MODEL.replace("class A", "class Order")
        + "    a: str = 'x'\n\n\nclass OrderWire(BaseModel):\n    b: str = 'y'\n"
    )
    rust = translate_source(source, "m.py").rust
    assert "pub struct Order {" in rust and "pub struct OrderWire {" in rust
    assert "struct __OrderWire" in rust and "struct __OrderWireWire" in rust


def test_a_utf8_bom_is_accepted() -> None:
    result = translate_source("﻿def f() -> int:\n    return 1\n", "m.py")
    assert not result.todos and result.stats["functions_clean"] == 1


def test_an_underscore_function_gets_a_valid_name() -> None:
    result = translate_source("def _(x: int) -> int:\n    return x\n", "m.py")
    assert "pub fn underscore_(" in result.rust and "fn _(" not in result.rust


def test_deeply_nested_lambdas_skip_rustfmt_and_are_never_clean() -> None:
    nested = "lambda a: " * 14 + "a"
    source = f"def f() -> int:\n    g = {nested}\n    return 1\n"
    result = translate_source(source, "m.py")
    assert any(d.code == "PY2RS031" and "skipped" in d.message for d in result.diagnostics)
    assert result.stats["functions_clean"] == 0 and result.not_clean


def test_a_formatting_failure_is_never_silent_or_clean(monkeypatch: pytest.MonkeyPatch) -> None:
    from python2rust.core.emit import translate

    monkeypatch.setattr(translate, "format_rust", lambda text, timeout=30.0: (text, "timed out"))
    result = translate_source("def f() -> int:\n    return 1\n", "m.py")
    assert any(d.code == "PY2RS031" for d in result.diagnostics)
    assert result.stats["functions_clean"] == 0 and "f" in result.not_clean


def test_clean_if_init_run_is_reported_beside_clean() -> None:
    source = "def f() -> int:\n    return 1\n\n\nprint('import time')\n"
    stats = translate_source(source, "m.py").stats
    assert (stats["functions_clean"], stats["functions_clean_if_init_run"]) == (0, 1)
    plain = translate_source("def f() -> int:\n    return 1\n", "m.py").stats
    assert (plain["functions_clean"], plain["functions_clean_if_init_run"]) == (1, 1)


def test_a_user_class_called_shared_does_not_collide_with_the_handle_type() -> None:
    source = "from pydantic import BaseModel\n\n\nclass Shared(BaseModel):\n    n: int = 0\n\n\ndef f(s: Shared, xs: list[Shared]) -> int:\n    return s.n + len(xs)\n"
    result = translate_source(source, "m.py")
    assert not result.todos and "rt::Shared<Shared>" in result.rust


def test_type_alias_statements_do_not_crash_the_translation() -> None:
    result = translate_source(
        "type Ids = list[int]\n\n\ndef f(x: Ids) -> int:\n    return len(x)\n", "m.py"
    )
    assert all(d.code != "PY2RS002" for d in result.diagnostics)


def test_async_code_with_rc_handles_says_so_and_arc_builds_arc_handles() -> None:
    source = "async def f(xs: list[int]) -> int:\n    return len(xs)\n"
    rc = translate_source(source, "m.py")
    assert any(d.code == "PY2RS060" for d in rc.diagnostics)
    arc = translate_source(source, "m.py", Config(shared="arc"))
    assert not any(d.code == "PY2RS060" for d in arc.diagnostics)


def test_recursion_drift_blocks_clean_for_direct_mutual_and_callers() -> None:
    source = """\
def direct(n: int) -> int:
    return direct(n - 1) if n else 0

def even(n: int) -> bool:
    return odd(n - 1) if n else True

def odd(n: int) -> bool:
    return even(n - 1) if n else False

def calls_cycle(n: int) -> bool:
    return even(n)

def independent(n: int) -> int:
    return n
"""
    result = translate_source(source, "recursion.py")
    assert not result.todos
    assert result.stats["functions_clean"] == 1
    assert set(result.not_clean) == {"direct", "even", "odd", "calls_cycle"}
    assert sum(d.code == "PY2RS061" for d in result.diagnostics) == 4


def test_surrogate_string_is_an_explicit_translation_error() -> None:
    result = translate_source('x = "\\ud800"\nprint(len(x))\n', "text.py")
    assert [(d.code, d.severity, d.line) for d in result.diagnostics] == [
        ("PY2RS062", "error", 1)
    ]
    result.rust.encode("utf-8")


def test_potential_snapshot_mutation_is_reported() -> None:
    result = translate_source(
        """\
def mutate(values: set[int]) -> None:
    for value in values:
        values.add(value + 1)

def read(values: set[int]) -> int:
    total = 0
    for value in values:
        total += value
    return total
""",
        "snapshot.py",
    )
    assert not result.todos
    assert result.not_clean == ("mutate",)
    assert any(d.code == "PY2RS063" for d in result.diagnostics)
