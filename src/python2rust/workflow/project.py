"""The project a workflow unit belongs to: every module of the plan (and its tests) as one translation.

A unit is never ported, fixed or judged alone. Translated alone, `shop/pricing.py` becomes `src/pricing.rs`
and `from shop.pricing import net` in a sibling is an unknown function; translated with its project it
is `crate::shop::pricing::net`. So `port`, `todos`, `verify`, `apply` and `done` all translate the whole
plan together (`--unit UNIT` on the CLI) and only narrow what they repair or report to the unit's files.

The core names a module from its path below the directory it is given. A source tree such as
`src/shop/cart.py` (named `shop.cart` by the plan) and its tests (`tests/test_cart.py`, which import
`shop.cart`) do not sit under one directory, so the sources are laid out in a scratch directory under
their module names for the core to read. Nothing but the core's input lives there: every result is
named after the real project-relative file.
"""

from __future__ import annotations

import ast
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from python2rust.cli.inputs import Source
from python2rust.errors import UsageError
from python2rust.verify import testrun
from python2rust.workflow import layout, planner


@dataclass(frozen=True)
class UnitScope:
    """All sources of the plan (modules and tests, sorted by display name) and the unit's own files."""

    root: Path
    unit: dict[str, Any]
    sources: list[Source]
    own: frozenset[str]


def is_blank(text: str) -> bool:
    """True for a module with no code: empty, comments only, or just a docstring."""
    try:
        body = ast.parse(text).body
    except SyntaxError:
        return False
    return all(isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) for n in body)


def unit_of(plan: dict[str, Any], unit_id: str) -> dict[str, Any]:
    unit = next((u for u in plan["units"] if u["id"] == unit_id), None)
    if unit is None:
        known = ", ".join(plan["order"][:8]) + (" ..." if len(plan["order"]) > 8 else "")
        raise UsageError(f"unknown unit {unit_id!r}; units in the plan: {known or 'none'}")
    return unit


def module_files(root: Path, plan: dict[str, Any]) -> dict[str, str | None]:
    """Every file of the plan -> where the core sees it (the module's own path, e.g. `shop/cart.py`).

    None for a file with no module name (a top-level `__init__.py` outside any package): it is
    translated on its own.
    """
    roots, _ = layout.source_roots(root)
    scopes = sorted(
        ((root / s).resolve() for s in plan["sources"]), key=lambda p: len(p.parts), reverse=True
    )
    out: dict[str, str | None] = {}
    for unit in plan["units"]:
        for rel in unit["files"]:
            file = (root / rel).resolve()
            scope = next((s for s in scopes if file.is_relative_to(s)), root)
            base = layout.base_for(file, roots, scope if scope.is_dir() else scope.parent)
            name, is_pkg = planner.dotted_name(file, base)
            parts = name.split(".") if name else []
            out[rel] = "/".join(parts) + ("/__init__.py" if is_pkg else ".py") if parts else None
    return out


def _read(root: Path, rel: str) -> str:
    try:
        return (root / rel).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise UsageError(f"{rel} cannot be read ({exc}); re-run `python2rust plan`") from exc


@contextmanager
def open_unit(root: Path, plan: dict[str, Any], unit: dict[str, Any]) -> Generator[UnitScope]:
    """The scope of `unit`, valid inside the `with` (the scratch layout is removed afterwards)."""
    files = module_files(root, plan)
    tests = sorted({t for u in plan["units"] for t in u["tests"]})
    with tempfile.TemporaryDirectory(prefix="python2rust-project-") as tmp:
        layout_dir = Path(tmp)
        sources: list[Source] = []
        for rel, mrel in [*files.items(), *((t, t) for t in tests)]:
            text = _read(root, rel)
            if mrel is None:  # no module name: translated on its own
                sources.append(Source(rel, Path(rel).name, text))
                continue
            dest = layout_dir / mrel
            if dest.exists():  # a test path a module already took: it cannot join the project
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
            sources.append(Source(rel, mrel, text, root=str(layout_dir)))
        sources.sort(key=lambda s: s.display)
        yield UnitScope(root, unit, sources, frozenset(unit["files"]))


def compile_scope(
    sources: list[Source], entries: list[dict[str, Any]], own: frozenset[str]
) -> list[int]:
    """Indices (into `sources`/`entries`) of what must compile and run together to judge `own`.

    The unit's files, the units they import (and what those import), and every test file that imports
    the unit, with what that test imports. Units that merely use the unit are left out: they are not
    ported yet and their own errors must not decide this unit's verdict.
    """
    by_name = {e["module"]["name"]: i for i, e in enumerate(entries) if e.get("module")}

    def deps(i: int) -> set[int]:
        mod = entries[i].get("module")
        return {by_name[d] for d in mod["depends_on"] if d in by_name} if mod else set()

    seed = {i for i, s in enumerate(sources) if s.display in own}
    need = seed | {
        i for i, s in enumerate(sources) if testrun.is_test_file(s.display) and deps(i) & seed
    }
    todo = list(need)
    while todo:
        for j in deps(todo.pop()) - need:
            need.add(j)
            todo.append(j)
    return [i for i in sorted(need) if entries[i]["rust"]]
