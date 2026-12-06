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
from collections.abc import Mapping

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
    "HTTPException": "Exception",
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
    def __init__(
        self,
        ctx: Ctx,
        esc: dict[str, set[str]],
        current_cls: str | None = None,
        self_name: str | None = None,
    ) -> None:
        self.ctx = ctx
        self.table = parents(ctx)
        self.esc = esc
        self.current_cls = current_cls
        self.self_name = self_name

    def visit(self, node: ast.AST, caught: list[set[str]], handler: set[str] | None) -> set[str]:
        out: set[str] = set()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef):
            return out
        if isinstance(node, ast.AnnAssign):
            out |= self.visit(node.target, caught, handler)
            if node.value is not None:
                out |= self.visit(node.value, caught, handler)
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
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            name = node.func.id
            if name in self.esc:
                out |= self._filter(self.esc[name], caught)
            elif f"{name}.__init__" in self.esc:
                out |= self._filter(self.esc[f"{name}.__init__"], caught)
            elif name in self.ctx.sigs:  # imported from another module of the project
                out |= self._filter(set(self.ctx.sigs[name].raises), caught)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            attr = node.func.attr
            if (
                self.current_cls
                and self.self_name
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == self.self_name
                and f"{self.current_cls}.{attr}" in self.esc
            ):
                out |= self._filter(self.esc[f"{self.current_cls}.{attr}"], caught)
            elif (
                isinstance(node.func.value, ast.Name) and f"{node.func.value.id}.{attr}" in self.esc
            ):
                out |= self._filter(self.esc[f"{node.func.value.id}.{attr}"], caught)
            else:
                for key, kinds in self.esc.items():
                    if "." in key and key.endswith(f".{attr}") and kinds:
                        out |= self._filter(kinds, caught)
        for child in ast.iter_child_nodes(node):
            out |= self.visit(child, caught, handler)
        return out

    def _filter(self, kinds: set[str], caught: list[set[str]]) -> set[str]:
        return {k for k in kinds if not any(is_a(k, c, self.table) for cs in caught for c in cs)}


TEST_RAISES = {"raises", "assertRaises", "assertRaisesRegex"}


def collect_catchable(tree: ast.AST) -> set[str]:
    """Exception class names that some `except` clause or `pytest.raises(...)` of `tree` names."""
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            out |= set(handler_kinds(node) or ["BaseException"])
        elif isinstance(node, ast.Call) and dotted(node.func).split(".")[-1] in TEST_RAISES:
            for a in node.args[:1]:
                out |= {
                    n
                    for n in (class_name(x) for x in (a.elts if isinstance(a, ast.Tuple) else [a]))
                    if n
                }
    return out


class _Sites:
    """Where a function can raise a built-in error, and which local functions it calls."""

    def __init__(self, ctx: Ctx, funcs: Mapping[str, ast.AST]) -> None:
        self.ctx, self.funcs = ctx, funcs
        self.table = parents(ctx)
        self.raising: list[tuple[str, tuple[frozenset[str], ...]]] = []  # (kind, caught)
        self.calls: list[tuple[str, tuple[frozenset[str], ...]]] = []

    def run(self, fn: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        for st in fn.body:
            self.visit(st, ())

    def add(self, kinds: tuple[str, ...], caught: tuple[frozenset[str], ...]) -> None:
        self.raising += [(k, caught) for k in kinds]

    def visit(self, node: ast.AST, caught: tuple[frozenset[str], ...]) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef):
            return
        if isinstance(node, ast.AnnAssign):
            self.visit(node.target, caught)
            if node.value is not None:
                self.visit(node.value, caught)
            return
        if isinstance(node, ast.Try | ast.TryStar):
            guarded: set[str] = set()
            for h in node.handlers:
                kinds = handler_kinds(h)
                guarded |= set(kinds) if kinds is not None else {"BaseException"}
            for st in node.body:
                self.visit(st, (*caught, frozenset(guarded)))
            for st in [*(s for h in node.handlers for s in h.body), *node.orelse, *node.finalbody]:
                self.visit(st, caught)
            return
        match node:
            case ast.Subscript(ctx=ast.Load(), slice=sl) if not isinstance(sl, ast.Slice):
                self.add(("KeyError", "IndexError"), caught)
            case ast.Subscript(ctx=ast.Store(), slice=sl) if not isinstance(sl, ast.Slice):
                self.add(("IndexError",), caught)
            case ast.BinOp(op=ast.FloorDiv() | ast.Mod() | ast.Div(), right=r) if not (
                isinstance(r, ast.Constant) and isinstance(r.value, int | float) and r.value
            ):
                self.add(("ZeroDivisionError",), caught)
            case ast.Call(func=ast.Name(id=("int" | "float")), args=[first, *_]) if not isinstance(
                first, ast.Constant
            ):
                self.add(("ValueError",), caught)
            case ast.Call(func=ast.Attribute(attr=("model_validate" | "model_validate_json"))):
                self.add(("ValidationError",), caught)
            case ast.Call(func=f):
                name = dotted(f)
                entry = self.ctx.library_entry(name)
                if entry and entry.get("raises"):
                    self.add((entry["raises"],), caught)
                if isinstance(f, ast.Name) and (f.id in self.funcs or f.id in self.ctx.sigs):
                    self.calls.append((f.id, caught))
                elif isinstance(f, ast.Name) and f"{f.id}.__init__" in self.funcs:
                    self.calls.append((f"{f.id}.__init__", caught))
                elif isinstance(f, ast.Attribute):
                    for key in self.funcs:
                        if "." in key and key.endswith(f".{f.attr}"):
                            self.calls.append((key, caught))
        for child in ast.iter_child_nodes(node):
            self.visit(child, caught)

    def uncaught(self, kind: str, caught: tuple[frozenset[str], ...]) -> bool:
        return not any(is_a(kind, c, self.table) for cs in caught for c in cs)

    def wanted(self, kind: str, caught: tuple[frozenset[str], ...], want: set[str]) -> bool:
        """Does a try in `caught`, or a caller that wants `want`, need `kind` as an exception?"""
        if any(is_a(kind, c, self.table) for cs in caught for c in cs):
            return True  # caught here, so a Result is needed up to that try
        return self.uncaught(kind, caught) and any(is_a(kind, w, self.table) for w in want)


def analyze_raises(
    tree: ast.Module, ctx: Ctx, seeds: set[str] | None = None
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """(escapes, propagates) per top-level function.

    `escapes`: exception class names that can escape a function (explicit raises and the built-in
    errors some caller catches); a non-empty set makes it return `Result<_, PyError>`.
    `propagates`: the built-in error classes the function must report as a Result because a try in
    some caller catches them, or because of `seeds` (the classes caught elsewhere in the project),
    or every class under config `builtin_errors = "always"`.
    """
    funcs: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {
        n.name: n for n in tree.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
    }
    method_owner: dict[str, tuple[str, str | None]] = {}
    for cls in tree.body:
        if isinstance(cls, ast.ClassDef) and (cls.name in ctx.models or cls.name in ctx.traits):
            for m in cls.body:
                if isinstance(m, ast.FunctionDef | ast.AsyncFunctionDef):
                    key = f"{cls.name}.{m.name}"
                    funcs[key] = m
                    pos = m.args.posonlyargs + m.args.args
                    method_owner[key] = (cls.name, pos[0].arg if pos else None)
    esc: dict[str, set[str]] = {name: set() for name in funcs}
    for _ in range(len(funcs) + 2):
        changed = False
        for name, fn in funcs.items():
            owner = method_owner.get(name)
            walker = _Escapes(ctx, esc, owner[0], owner[1]) if owner else _Escapes(ctx, esc)
            found: set[str] = set()
            for st in fn.body:
                found |= walker.visit(st, [], None)
            if found != esc[name]:
                esc[name], changed = found, True
        if not changed:
            break
    sites: dict[str, _Sites] = {}
    for name, fn in funcs.items():
        sites[name] = _Sites(ctx, funcs)
        sites[name].run(fn)
    table = parents(ctx)
    outside = (seeds or set()) | (
        set(BUILTIN_PARENTS) if ctx.cfg.builtin_errors == "always" else set()
    )
    may: dict[str, set[str]] = {name: set() for name in funcs}  # built-in errors that can escape
    need: dict[str, set[str]] = {name: set() for name in funcs}
    for _ in range(2 * len(funcs) + 4):
        changed = False
        for name, st in sites.items():
            may_now = {k for k, caught in st.raising if st.uncaught(k, caught)}
            for callee, caught in st.calls:
                known = may.get(callee, set())
                may_now |= {k for k in known if st.uncaught(k, caught)}
            want_here = need[name] | {k for k in may_now if any(is_a(k, o, table) for o in outside)}
            for callee, caught in st.calls:
                if callee not in funcs:
                    continue
                mine = may.get(callee, set())
                wanted = {k for k in mine if st.wanted(k, caught, want_here)}
                if not wanted <= need[callee]:
                    need[callee] |= wanted
                    changed = True
            if may_now != may[name]:
                may[name], changed = may_now, True
        if not changed:
            break
    propagates: dict[str, set[str]] = {}
    for name in funcs:
        direct = {k for k in may[name] if any(is_a(k, o, table) for o in outside)}
        propagates[name] = (need[name] | direct) & may[name] if may[name] else set()
        esc[name] = esc[name] | propagates[name]
    return esc, propagates
