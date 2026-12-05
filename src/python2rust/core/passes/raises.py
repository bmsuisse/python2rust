"""Exception kinds and the raise-set analysis (which exceptions can escape which function).

A function is *fallible* (returns `Result<T, rt::PyError>`) when an exception can escape it: an
explicit `raise` that no enclosing `except` catches, or a call to a fallible function of the same
module (fixpoint over the call graph). Python's built-in operation errors (`xs[i]`, `d[k]`, `int(s)`,
division) are Results only inside a `try` that catches them, and panics elsewhere (drift PY2RS045):
making every index a Result would make nearly every function fallible. Unknown callees are not
followed (a call to an unknown function is already a TODO).
"""

from __future__ import annotations

import ast

from ..frontend.names import const_name
from ..ir.types import dotted
from ..lower.context import Ctx

BUILTIN_PARENTS: dict[str, str | None] = {
    "BaseException": None,
    "Exception": "BaseException",
    "ArithmeticError": "Exception",
    "ZeroDivisionError": "ArithmeticError",
    "OverflowError": "ArithmeticError",
    "LookupError": "Exception",
    "IndexError": "LookupError",
    "KeyError": "LookupError",
    "ValueError": "Exception",
    "JSONDecodeError": "ValueError",
    "ValidationError": "ValueError",
    "error": "Exception",
    "TypeError": "Exception",
    "AttributeError": "Exception",
    "AssertionError": "Exception",
    "RuntimeError": "Exception",
    "NotImplementedError": "RuntimeError",
    "OSError": "Exception",
    "FileNotFoundError": "OSError",
    "TimeoutError": "OSError",
    "StopIteration": "Exception",
}


RUST_KIND_NAMES = {"error": "RE_ERROR"}  # re.error is spelled RE_ERROR in python2rust-rt


def parents(ctx: Ctx) -> dict[str, str | None]:
    return {**BUILTIN_PARENTS, **ctx.exceptions}


def is_a(kind: str, ancestor: str, table: dict[str, str | None]) -> bool:
    seen: set[str] = set()
    cur: str | None = kind
    while cur is not None and cur not in seen:
        if cur == ancestor:
            return True
        seen.add(cur)
        cur = table.get(cur)
    return False


def kind_ref(ctx: Ctx, name: str) -> str | None:
    """The Rust path of the static `ExcKind` for a Python exception class (None if unknown)."""
    mapped = ctx.cfg.exception_map.get(name)
    if mapped:
        return mapped
    if name in BUILTIN_PARENTS:
        return f"rt::kinds::{RUST_KIND_NAMES.get(name) or const_name(name)}"
    return const_name(name) if name in ctx.exceptions else None


def class_name(node: ast.expr | None) -> str | None:
    """`ValueError`, `errors.MyError` -> the last component; calls give their callee's name."""
    if isinstance(node, ast.Call):
        node = node.func
    return dotted(node).split(".")[-1] if node is not None else None


def handler_kinds(h: ast.ExceptHandler) -> list[str] | None:
    """The class names an `except` clause catches (None for a bare `except:`)."""
    if h.type is None:
        return None
    nodes = h.type.elts if isinstance(h.type, ast.Tuple) else [h.type]
    return [n for n in (class_name(x) for x in nodes) if n]


class _Escapes:
    def __init__(self, ctx: Ctx, esc: dict[str, set[str]]) -> None:
        self.table = parents(ctx)
        self.esc = esc

    def visit(self, node: ast.AST, caught: list[set[str]], handler: set[str] | None) -> set[str]:
        out: set[str] = set()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef):
            return out
        if isinstance(node, ast.Try | ast.TryStar):
            guarded: set[str] = set()
            for h in node.handlers:
                kinds = handler_kinds(h)
                guarded |= set(kinds) if kinds is not None else {"BaseException"}
            for st in node.body:
                out |= self.visit(st, [*caught, guarded], handler)
            for h in node.handlers:
                held = set(handler_kinds(h) or ["BaseException"])
                for st in h.body:
                    out |= self.visit(st, caught, held)
            for st in [*node.orelse, *node.finalbody]:
                out |= self.visit(st, caught, handler)
            return out
        if isinstance(node, ast.Raise):
            kind = class_name(node.exc) if node.exc is not None else None
            if node.exc is None or kind not in self.table:
                kinds = handler if handler else {"Exception"}
            else:
                kinds = {kind}
            out |= self._filter(kinds, caught)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in self.esc
        ):
            out |= self._filter(self.esc[node.func.id], caught)
        for child in ast.iter_child_nodes(node):
            out |= self.visit(child, caught, handler)
        return out

    def _filter(self, kinds: set[str], caught: list[set[str]]) -> set[str]:
        return {k for k in kinds if not any(is_a(k, c, self.table) for cs in caught for c in cs)}


def analyze_raises(tree: ast.Module, ctx: Ctx) -> dict[str, set[str]]:
    """Exception class names that can escape each top-level (sync) function."""
    funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)}
    esc: dict[str, set[str]] = {name: set() for name in funcs}
    walker = _Escapes(ctx, esc)
    for _ in range(len(funcs) + 2):
        changed = False
        for name, fn in funcs.items():
            found: set[str] = set()
            for st in fn.body:
                found |= walker.visit(st, [], None)
            if found != esc[name]:
                esc[name], changed = found, True
        if not changed:
            break
    return esc
