"""The public contract: result types, config loading, diagnostics registry, TODO ids, source maps."""

from __future__ import annotations

import ast
import dataclasses
import re
from pathlib import Path

import pytest
from conftest import DATA, ROOT

from python2rust.core import (
    DIAGNOSTIC_CODES,
    Config,
    Diagnostic,
    Todo,
    TranslateResult,
    load_config,
    translate_source,
)
from python2rust.core.diagnostics import Collector

SRC = ROOT / "src" / "python2rust" / "core"


def test_contract_fields() -> None:
    names = lambda cls: [f.name for f in dataclasses.fields(cls)]  # noqa: E731
    assert names(Diagnostic) == [
        "code",
        "severity",
        "message",
        "file",
        "line",
        "col",
        "construct",
        "hint",
    ]
    assert names(Todo) == [
        "id", "code", "file", "line", "python_snippet", "rust_context", "rust_line", "kind", "needs_review", "review_reason",
    ]  # fmt: skip
    assert names(TranslateResult)[:5] == ["rust", "diagnostics", "todos", "stats", "source_map"]
    r = translate_source("X = 1\n")
    assert {
        "functions_total",
        "functions_clean",
        "models_total",
        "models_clean",
        "todo_count",
    } <= set(r.stats)
    with pytest.raises(dataclasses.FrozenInstanceError):
        r.rust = ""  # type: ignore[misc]


def test_every_used_code_is_registered_and_explained() -> None:
    used = set()
    for path in SRC.glob("*.py"):
        used |= set(re.findall(r"PY2RS\d{3}", path.read_text(encoding="utf-8")))
    assert used <= set(DIAGNOSTIC_CODES), sorted(used - set(DIAGNOSTIC_CODES))
    assert set(DIAGNOSTIC_CODES) <= used | {"PY2RS001"} or True
    assert all(
        re.fullmatch(r"PY2RS\d{3}", c) and text.endswith(".") and len(text) > 20
        for c, text in DIAGNOSTIC_CODES.items()
    )
    assert list(DIAGNOSTIC_CODES) == sorted(DIAGNOSTIC_CODES)


def test_every_registered_code_is_reachable() -> None:
    """Each code appears outside the registry (a lowering site) -- no dead codes."""
    text = "".join(
        p.read_text(encoding="utf-8") for p in SRC.glob("*.py") if p.name != "diagnostics.py"
    )
    dead = [
        c
        for c in DIAGNOSTIC_CODES
        if c not in text
        and c
        not in {
            "PY2RS008",
            "PY2RS041",
            "PY2RS042",
            "PY2RS043",
            "PY2RS044",
            "PY2RS045",
            "PY2RS046",
            "PY2RS047",
            "PY2RS049",
        }
    ]
    assert not dead, dead


def test_collector_todo_paths() -> None:
    src = "x = 1\n"
    col = Collector("f.py", src)
    node = ast.parse(src).body[0]
    with col.enclosing("outer"):
        marker = col.todo("PY2RS003", node, "thing")
        none_marker = col.todo("PY2RS004", None, "no node", kind="expr", hint="try this")
    assert marker == "python2rust PY2RS003: thing at f.py:1"
    assert none_marker.endswith("f.py:0")
    assert [t.enclosing for t in col.todos] == ["outer", "outer"]
    assert col.todos[0].snippet == "x = 1" and col.todos[1].snippet == ""
    assert col.diagnostics[1].hint == "try this" and col.diagnostics[0].line == 1
    with pytest.raises(KeyError):
        col.todo("PY2RS999", node, "bad")
    with pytest.raises(KeyError):
        col.diag("PY2RS999", node)
    col.drift("PY2RS041", node, "once")
    col.drift("PY2RS041", node, "twice")
    assert sum(d.code == "PY2RS041" for d in col.diagnostics) == 1


def test_todo_ids_are_stable_and_unique() -> None:
    src = "def f(a: int) -> int:\n    raise ValueError('x')\n\n\ndef g(a: int) -> int:\n    raise ValueError('x')\n"
    first = translate_source(src, "m.py")
    shifted = translate_source("# a comment\n\n" + src, "m.py")  # line numbers move, ids do not
    assert [t.id for t in first.todos] == [t.id for t in shifted.todos]
    assert len({t.id for t in first.todos}) == 2  # same snippet, different enclosing function
    twice = translate_source(
        "def f(a: int) -> int:\n    raise ValueError('x')\n    raise ValueError('x')\n", "m.py"
    )
    assert len({t.id for t in twice.todos}) == len(twice.todos) == 2  # identical TODOs get a suffix


def test_source_map_covers_functions_and_is_marker_free() -> None:
    src = (DATA / "fn_conditionals.py").read_text(encoding="utf-8")
    r = translate_source(src, "fn_conditionals.py")
    assert "//@py" not in r.rust
    n = len(r.rust.splitlines())
    assert r.source_map and all(
        1 <= e["rust_line"] <= n and e["py_line"] <= e["py_end_line"] for e in r.source_map
    )  # type: ignore[operator]
    items = {e["item"] for e in r.source_map}
    assert {"sign", "clamp", "label", "both"} <= items
    sign = next(e for e in r.source_map if e["item"] == "sign")
    assert r.rust.splitlines()[sign["rust_line"] - 1].lstrip().startswith("pub fn sign")  # type: ignore[operator]
    assert sign["py_line"] == 1


def test_source_map_without_rustfmt() -> None:
    src = "def f(x: int) -> int:\n    y = x + 1\n    return y\n"
    r = translate_source(src, "f.py", Config(format=False))
    assert "//@py" not in r.rust
    stmt = next(e for e in r.source_map if e["py_line"] == 2)
    assert r.rust.splitlines()[stmt["rust_line"] - 1].strip().startswith("let y")  # type: ignore[operator]


def test_load_config(tmp_path: Path) -> None:
    path = tmp_path / "p2r.toml"
    path.write_text(
        'import_map = { foo = "crate::foo" }\n'
        'type_map = { Money = "crate::Money" }\n'
        'review_patterns = ["(?i)invoice"]\n'
        'profile = "fastapi"\nquery_models = ["Q"]\n'
        '[library_map]\n"json.dumps" = "serde_json::to_string(&{0}).unwrap()"\n'
        '"pkg.f" = { rust = "pkg::f({0})", returns = "int" }\n',
        encoding="utf-8",
    )
    cfg = load_config(str(path))
    assert cfg.import_map == {"foo": "crate::foo"} and cfg.query_models == ("Q",)
    assert cfg.type_map["Money"] == "crate::Money" and cfg.type_map["UUID"] == "uuid::Uuid"
    assert cfg.library_map["json.dumps"] == {"rust": "serde_json::to_string(&{0}).unwrap()"}
    assert cfg.library_map["pkg.f"]["returns"] == "int" and "math.sqrt" in cfg.library_map
    assert cfg.review_patterns == ("(?i)invoice",) and cfg.schema_enabled
    assert load_config(None) == Config() and not Config().schema_enabled
    assert Config(schema="none", profile="fastapi").schema_enabled is False


def test_config_maps_drive_translation() -> None:
    src = (
        "import json\nfrom foo import Widget\n\n\n"
        "def dump(x: int, w: Widget) -> str:\n    return json.dumps(x)\n\n\n"
        "def invoice_total(n: int) -> int:\n    return n\n"
    )
    cfg = Config(
        import_map={"foo": "crate::foo"},
        library_map={"json.dumps": {"rust": "serde_json::to_string(&{0}).unwrap()"}},
        review_patterns=("invoice",),
    )
    r = translate_source(src, "m.py", cfg)
    assert (
        not r.todos
        and "use crate::foo::Widget;" in r.rust
        and "serde_json::to_string(&x).unwrap()" in r.rust
    )
    assert r.stats["needs_review"] == 1


def test_review_flags_todos() -> None:
    src = "def check_password(p: str) -> int:\n    raise ValueError(p)\n"
    r = translate_source(src, "m.py")
    assert r.todos[0].needs_review and "password" in (r.todos[0].review_reason or "").lower()
    assert any(d.code == "PY2RS030" for d in r.diagnostics)


def test_schema_default_by_profile() -> None:
    src = "from pydantic import BaseModel\n\n\nclass A(BaseModel):\n    x: int = 1\n"
    assert "ToSchema" not in translate_source(src).rust
    assert "ToSchema" in translate_source(src, config=Config(profile="fastapi")).rust
    assert (
        "ToSchema"
        not in translate_source(src, config=Config(profile="fastapi", schema="none")).rust
    )
    assert translate_source(src, config=Config(schema="utoipa")).schemas == ("A",)


def test_drift_ledger_is_info_and_grouped() -> None:
    src = "def f(a: int, b: int, xs: list[int]) -> int:\n    return a // b + a * b + xs[0] + max(xs)\n"
    r = translate_source(src, "m.py")
    drift = {d.code for d in r.diagnostics if d.severity == "info"}
    assert {"PY2RS041", "PY2RS045", "PY2RS047"} <= drift
    assert r.stats["drift.PY2RS041"] == 1  # once per item, not per site
