"""Shared config file (core vs CLI tables) and the Rust context of item-level TODOs."""

from __future__ import annotations

from pathlib import Path

import pytest

from python2rust.core import load_config, translate_source

SHARED = """
profile = "fastapi"
i64_models = true

[import_map]
"app.base" = "crate::base"

[core]
omit_none = true
set_type = "btreeset"

[agent]
model = "some-model"
max_steps = 12

[judge]
rubric = "strict"

[equivalence]
runs = 3

[patch_gate]
reject = ["panic!"]
"""


def test_cli_tables_are_ignored_and_core_tables_are_read(tmp_path: Path) -> None:
    path = tmp_path / "python2rust.toml"
    path.write_text(SHARED, encoding="utf-8")
    cfg = load_config(str(path))
    assert (cfg.profile, cfg.i64_models, cfg.omit_none, cfg.set_type) == (
        "fastapi",
        True,
        True,
        "btreeset",
    )
    assert cfg.import_map == {"app.base": "crate::base"}


def test_a_core_table_overrides_the_top_level(tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    path.write_text('set_type = "hashset"\n[core]\nset_type = "indexset"\n', encoding="utf-8")
    assert load_config(str(path)).set_type == "indexset"


SOURCES = {
    "missing annotation": "def a(x: int) -> int:\n    return x\n\n\ndef b(y):\n    return y\n\n\ndef c(z: int) -> int:\n    return z\n",
    "module value": "def a(x: int) -> int:\n    return x\n\n\nLIMIT = compute()\n\n\ndef c(z: int) -> int:\n    return z\n",
    "unknown class": "def a(x: int) -> int:\n    return x\n\n\nclass K:\n    def m(self) -> int:\n        return 1\n\n\ndef c(z: int) -> int:\n    return z\n",
    "nested class": "def a(x: int) -> int:\n    return x\n\n\ndef c(z: int) -> int:\n    return z\n\n\nclass K:\n    pass\n",
}


@pytest.mark.parametrize("name", sorted(SOURCES))
def test_item_todo_context_is_the_todos_own_item(name: str) -> None:
    result = translate_source(SOURCES[name], "m.py")
    items = [t for t in result.todos if t.kind in ("item", "const", "class")]
    assert items, name
    lines = result.rust.splitlines()
    for t in items:
        context = t.rust_context.splitlines()
        assert f"python2rust {t.id} " in t.rust_context, name
        assert "todo!(" in lines[t.rust_line - 1]
        # the item's own lines are in the middle of the context, not just the neighbours' text
        stub = next(i for i, line in enumerate(context) if f"python2rust {t.id} " in line)
        assert (
            context[stub - 1 if "todo!(" not in context[stub] else stub]
            .lstrip()
            .startswith(("todo!(", "fn py2rs_todo_"))
        )
