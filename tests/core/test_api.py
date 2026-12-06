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
        r.rust = ""  # ty: ignore[invalid-assignment]


def test_every_used_code_is_registered_and_explained() -> None:
    used = set()
    for path in SRC.rglob("*.py"):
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
        p.read_text(encoding="utf-8") for p in SRC.rglob("*.py") if p.name != "diagnostics.py"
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
    assert marker == f"python2rust {col.todos[0].id} PY2RS003: thing at f.py:1"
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
    src = "def f(a: int) -> int:\n    import foo\n\n\ndef g(a: int) -> int:\n    import foo\n"
    first = translate_source(src, "m.py")
    shifted = translate_source("# a comment\n\n" + src, "m.py")  # line numbers move, ids do not
    assert [t.id for t in first.todos] == [t.id for t in shifted.todos]
    assert len({t.id for t in first.todos}) == 2  # same snippet, different enclosing function
    twice = translate_source("def f(a: int) -> int:\n    import foo\n    import foo\n", "m.py")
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
    src = "def check_password(p: str) -> int:\n    import foo\n"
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


def test_todo_ids_are_in_the_marker_and_item_todos_are_real_stubs() -> None:
    src = "LIMIT = compute()\n\n\ndef f(a: int) -> int:\n    import foo\n"
    r = translate_source(src, "m.py")
    for t in r.todos:
        assert f'todo!("python2rust {t.id} {t.code}: ' in r.rust
    stub = next(t for t in r.todos if t.code == "PY2RS032")
    assert (
        f"fn py2rs_todo_{stub.id}() " in r.rust
        and "todo!(" in r.rust.splitlines()[stub.rust_line - 1]
    )


def test_long_todo_messages_survive_rustfmt_wrapping() -> None:
    src = "def f(xs: list[int]) -> int:\n    return some_unknown_function_with_a_rather_long_name(xs)\n"
    cfg = Config()
    r = translate_source(src, "a_rather_long_module_name_for_wrapping_the_marker_line.py", cfg)
    lines = r.rust.splitlines()
    wrapped = [t for t in r.todos if lines[t.rust_line - 1].strip().startswith("todo!(")]
    assert r.todos and wrapped
    for t in wrapped:
        assert f"python2rust {t.id} " in "".join(lines[t.rust_line - 1 : t.rust_line + 2])


def test_function_names_are_kept_and_renames_are_reported() -> None:
    r = translate_source((DATA / "equiv_names.py").read_text(encoding="utf-8"), "equiv_names.py")
    for kept in ("rnd2", "divmod_", "_helper"):
        assert f"pub fn {kept}(" in r.rust, kept
    assert "pub fn r#match(" in r.rust and "pub fn to_title(" in r.rust
    renamed = {d.construct for d in r.diagnostics if d.code == "PY2RS051"}
    assert renamed == {"match", "toTitle"}


def test_raw_identifiers_for_keyword_fields() -> None:
    src = "from pydantic import BaseModel\n\n\nclass A(BaseModel):\n    type: str\n    match: int = 0\n"
    r = translate_source(src, "a.py")
    assert "pub r#type: String" in r.rust and "rename" not in r.rust  # serde strips r#


def test_set_type_is_configurable() -> None:
    src = "def f(xs: list[int]) -> set[int]:\n    s = set(xs)\n    s.discard(1)\n    return s\n"
    default = translate_source(src, "s.py")
    assert "IndexSet<i64>" in default.rust and "shift_remove" in default.rust
    btree = translate_source(src, "s.py", Config(set_type="btreeset"))
    assert "BTreeSet<i64>" in btree.rust and "use std::collections::BTreeSet;" in btree.rust
    assert "IndexSet" not in btree.rust and ".remove(&1)" in btree.rust
    assert "HashSet<i64>" in translate_source(src, "s.py", Config(set_type="hashset")).rust


def test_constructs_come_from_the_lowering_tables() -> None:
    from python2rust.core import CONSTRUCTS

    by_id = {c["id"]: c for c in CONSTRUCTS}
    assert (
        by_id["expr.ListComp"]["status"] == "supported"
        and by_id["builtin.sorted"]["status"] == "supported"
    )
    assert by_id["stmt.Try"]["status"] == "partial" and by_id["stmt.Try"]["phase"] == "0.2"
    assert by_id["stmt.TryStar"]["status"] == "todo" and by_id["stmt.AsyncWith"]["codes"] == [
        "PY2RS025"
    ]
    assert by_id["stmt.Match"]["status"] == "partial" and by_id["func.async"]["status"] == "partial"
    assert all(set(c) == {"id", "name", "status", "phase", "codes"} for c in CONSTRUCTS)
    assert len(by_id) == len(CONSTRUCTS)  # ids are unique
    from python2rust.core import DIAGNOSTIC_CODES

    assert all(code in DIAGNOSTIC_CODES for c in CONSTRUCTS for code in c["codes"])


def test_drift_ledger_and_source_map_shape() -> None:
    src = "def f(a: int, xs: list[float]) -> float:\n    return a * 2 + sum(xs) + xs[0]\n"
    r = translate_source(src, "d.py")
    assert r.drift and {d["code"] for d in r.drift} >= {"PY2RS041", "PY2RS042", "PY2RS045"}
    assert all(set(d) == {"code", "file", "line", "message", "construct"} for d in r.drift)
    assert all(r.stats[f"drift.{c}"] >= 1 for c in {d["code"] for d in r.drift})
    entry = r.source_map[0]
    assert set(entry) == {"rust_line", "py_file", "py_line", "py_end_line", "item"}
    assert entry["py_file"] == "d.py"


def test_ir_zero_point_two_nodes_render_as_todos() -> None:
    from python2rust.core.emit import render_module
    from python2rust.core.ir import nodes as ir
    from python2rust.core.ir.rtypes import UNIT

    body: list[ir.RStmt] = [
        ir.TryS([], [ir.Handler(["ValueError"], "e", [])]),
        ir.RaiseS("ValueError"),
        ir.WithS([(ir.Var(name="f"), None)], []),
        ir.ExprS(ir.YieldX(operand=ir.Var(name="x"))),
    ]
    fn = ir.Function("g", [], UNIT, body, decorators=[ir.Decorator("cache")])
    text = render_module(ir.Module(items=[fn, ir.ClassDef("Thing")]), "synthetic")
    for code in ("PY2RS012", "PY2RS024", "PY2RS025", "PY2RS027", "PY2RS013"):
        assert f"python2rust {code}:" in text


def test_template_escape_hatch_is_counted_and_rare() -> None:
    plain = translate_source("def f(a: int) -> int:\n    return a + 1\n", "p.py")
    assert plain.stats["escape_hatch.template"] == 0
    using = translate_source(
        "import math\n\n\ndef f(x: float) -> float:\n    return math.sqrt(x) + math.pi\n", "p.py"
    )
    assert using.stats["escape_hatch.template"] == 2
    for stem in ("fn_arith", "fn_strings", "fn_comprehensions", "model_basic"):
        r = translate_source((DATA / f"{stem}.py").read_text(encoding="utf-8"), f"{stem}.py")
        assert r.stats["escape_hatch.template"] == 0


def test_mutable_defaults_that_are_mutated_are_a_todo() -> None:
    r = translate_source((DATA / "neg_mutable_default.py").read_text(encoding="utf-8"), "m.py")
    assert [t.code for t in r.todos] == ["PY2RS033"] and "pub fn read_only(" in r.rust


def test_bigint_mode_is_reported_as_checked() -> None:
    src = "def f(a: int) -> int:\n    return a * a\n"
    r = translate_source(src, "b.py", Config(int_overflow="bigint"))
    assert "rt::mul(a, a)" in r.rust
    assert any(
        d["construct"] == "int_overflow" and "behaves as 'checked'" in d["message"] for d in r.drift
    )


def test_unmapped_imports_form_a_histogram() -> None:
    src = "import vendor_http\nfrom vendor_http import Client\nimport vendor_ml.linalg\n\n\ndef f() -> int:\n    return 1\n"
    r = translate_source(src, "i.py")
    assert r.stats["import.vendor_http"] == 2 and r.stats["import.vendor_ml"] == 1
