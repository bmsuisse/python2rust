"""Hostile inputs: translation never raises and always returns output."""

from __future__ import annotations

import pytest

from python2rust.core import Config, translate_source


def test_syntax_error_is_a_diagnostic() -> None:
    r = translate_source("def f(:\n    pass\n", "bad.py")
    assert r.diagnostics[0].code == "PY2RS001" and r.diagnostics[0].severity == "error"
    assert r.diagnostics[0].line == 1 and r.rust.startswith("//") and not r.todos
    assert r.stats["todo_count"] == 0


@pytest.mark.parametrize(
    "source", ["", "\n\n", "# only a comment\n", '"""just a docstring"""\n', "\x00"]
)
def test_empty_and_odd_files(source: str) -> None:
    r = translate_source(source, "e.py")
    assert isinstance(r.rust, str) and r.rust.endswith("\n")
    assert r.stats["functions_total"] == 0


def test_pep758_except_without_parentheses_parses() -> None:
    src = "def f(s: str) -> int:\n    try:\n        return int(s)\n    except ValueError, TypeError:\n        return 0\n"
    r = translate_source(src, "p.py")
    assert not any(d.code == "PY2RS001" for d in r.diagnostics) and not r.todos
    assert "is_a(&rt::kinds::VALUE_ERROR) || " in r.rust


def test_deep_nesting_does_not_raise() -> None:
    expr = "(" * 150 + "1" + ")" * 150
    r1 = translate_source(f"X = {expr}\n\n\ndef f() -> int:\n    return {expr}\n", "d.py")
    body = "    return 1\n"
    for i in range(60):
        body = (
            f"{'    ' * (i + 1)}if True:\n" + body.replace("    return", "    " + "    return", 1)
            if False
            else body
        )
    nested = (
        "def g(x: int) -> int:\n"
        + "".join(f"{'    ' * (i + 1)}if x > {i}:\n" for i in range(60))
        + f"{'    ' * 61}return x\n    return 0\n"
    )
    r2 = translate_source(nested, "n.py")
    chain = "def h(x: int) -> int:\n    return " + " + ".join(["x"] * 400) + "\n"
    r3 = translate_source(chain, "c.py")
    for r in (r1, r2, r3):
        assert r.rust


def test_extremely_deep_expression_is_a_diagnostic_not_a_crash() -> None:
    r = translate_source("X = " + "[" * 5000 + "]" * 5000 + "\n", "deep.py")
    assert r.rust and (r.diagnostics or r.todos)


def test_huge_literals() -> None:
    items = ", ".join(str(i) for i in range(5000))
    r = translate_source(f"BIG = [{items}]\n\n\ndef n() -> int:\n    return {10**30}\n", "h.py")
    assert "BIG" in r.rust
    assert any(
        t.code == "PY2RS009" for t in r.todos
    )  # i64 overflow literal is a TODO, not a wrong number


def test_unicode_identifiers_and_strings() -> None:
    r = translate_source('def größe(名前: str) -> str:\n    return f"{名前}ß" + "日本語"\n', "u.py")
    assert not r.todos and "größe" in r.rust and "日本語" in r.rust


def test_no_format_output_is_still_clean() -> None:
    r = translate_source("def f(a: int) -> int:\n    return a + 1\n", "f.py", Config(format=False))
    assert "pub fn f(a: i64) -> i64" in r.rust and "//@py" not in r.rust


def test_translation_is_deterministic() -> None:
    src = "def f(xs: list[int]) -> dict[int, str]:\n    return {x: str(x) for x in xs}\n"
    assert translate_source(src, "d.py").rust == translate_source(src, "d.py").rust
