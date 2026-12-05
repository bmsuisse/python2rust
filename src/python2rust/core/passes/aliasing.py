"""May-alias check for values that are stored somewhere and mutated afterwards.

Python shares one object between every name and container that holds it; the Rust translation
clones a value wherever it is moved (see `ownership`). That is only equivalent while neither copy
changes afterwards, so a store that is followed by a mutation (of the value itself, or of the
container's elements while the value is still used) is reported instead of silently copied.

The check is conservative and works on source positions: it runs on the Python AST before types
are known, and the lowering raises PY2RS040 only when the stored name has a mutable type.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass

from .analysis import MUTATING_METHODS

Pos = tuple[int, int]
STORING_METHODS = {"append": 0, "appendleft": 0, "add": 0, "insert": 1, "push": 0}
SHARING_METHODS = {"extend": 0, "update": 0}  # the argument's elements become shared
COPIERS = {"list", "dict", "set", "tuple", "sorted", "reversed", "frozenset"}


def _pos(node: ast.AST) -> Pos:
    return (getattr(node, "lineno", 0), getattr(node, "col_offset", 0))


def _chain(node: ast.expr) -> tuple[str | None, int]:
    """(root name, number of subscripts/attributes between the root and `node`)."""
    depth = 0
    while isinstance(node, ast.Subscript | ast.Attribute):
        node, depth = node.value, depth + 1
    return (node.id, depth) if isinstance(node, ast.Name) else (None, depth)


Path = tuple[int, ...]  # the statement lists an event sits in, outermost first


def _paths(body: list[ast.stmt], prefix: Path, out: dict[int, Path]) -> None:
    here = (*prefix, id(body))
    for s in body:
        out[id(s)] = here
        for name in ("body", "orelse", "finalbody"):
            inner = getattr(s, name, None)
            if isinstance(inner, list) and inner and isinstance(inner[0], ast.stmt):
                _paths(inner, here, out)
        for h in getattr(s, "handlers", []):
            _paths(h.body, here, out)
        for c in getattr(s, "cases", []):
            _paths(c.body, here, out)


@dataclass
class _Store:
    node: ast.Name
    dest: str | None  # the container or alias that now holds the value
    alias: bool  # `b = a`: any mutation of `b` is a mutation of `a`
    pos: Pos
    loops: tuple[int, ...]
    path: Path = ()
    elements: bool = False  # only the elements are shared (a shallow copy), not the value itself


@dataclass
class _Mut:
    name: str
    depth: int  # 0: the object itself, >= 1: reached through an element or attribute
    pos: Pos
    loops: tuple[int, ...]


class _Events(ast.NodeVisitor):
    def __init__(self) -> None:
        self.stores: list[_Store] = []
        self.muts: list[_Mut] = []
        self.reads: list[tuple[str, Pos, tuple[int, ...]]] = []
        self.assigned: list[tuple[str, Pos, tuple[int, ...], Path]] = []
        self.paths: dict[int, Path] = {}
        self.cur: Path = ()
        self.returns: list[tuple[str, Pos]] = []
        self.loops: list[int] = []
        self.loop_vars: list[tuple[str, str | None]] = []  # (loop variable, iterated root)

    # -- helpers --------------------------------------------------------------------------
    def visit(self, node: ast.AST) -> None:
        if isinstance(node, ast.stmt):
            saved, self.cur = self.cur, self.paths.get(id(node), self.cur)
            super().visit(node)
            self.cur = saved
        else:
            super().visit(node)

    def _store(self, value: ast.expr | None, dest: str | None, alias: bool, at: ast.AST) -> None:
        if isinstance(value, ast.Name):
            self.stores.append(_Store(value, dest, alias, _pos(at), tuple(self.loops), self.cur))

    def _share(self, value: ast.expr | None, dest: str | None, at: ast.AST) -> None:
        """`list(a)`, `a[:]`, `a.copy()`, `a + b`, `[*a]`, `b.extend(a)`: new container, shared elements."""
        found: list[ast.expr] = []
        if isinstance(value, ast.Call):
            f = value.func
            if isinstance(f, ast.Name) and f.id in COPIERS:
                found = value.args[:1]
            elif isinstance(f, ast.Attribute) and f.attr in ("copy", "keys", "values"):
                found = [f.value]
        elif isinstance(value, ast.Subscript) and isinstance(value.slice, ast.Slice):
            found = [value.value]
        elif isinstance(value, ast.BinOp) and isinstance(value.op, ast.Add):
            found = [value.left, value.right]
        elif isinstance(value, ast.List):
            found = [e.value for e in value.elts if isinstance(e, ast.Starred)]
        for n in found:
            if isinstance(n, ast.Name):
                self.stores.append(
                    _Store(n, dest, False, _pos(at), tuple(self.loops), self.cur, elements=True)
                )

    def _mut(self, target: ast.expr, at: ast.AST) -> None:
        name, depth = _chain(target)
        if name:
            self.muts.append(_Mut(name, depth, _pos(at), tuple(self.loops)))

    def _bind(self, target: ast.expr, at: ast.AST) -> None:
        for n in ast.walk(target):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                self.assigned.append((n.id, _pos(at), tuple(self.loops), self.cur))

    # -- visitors -------------------------------------------------------------------------
    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Load):
            self.reads.append((node.id, _pos(node), tuple(self.loops)))

    def visit_Call(self, node: ast.Call) -> None:
        f = node.func
        if isinstance(f, ast.Attribute):
            dest, _ = _chain(f.value)
            slot = STORING_METHODS.get(f.attr)
            if slot is not None and len(node.args) > slot:
                self._store(node.args[slot], dest, False, node)
            share = SHARING_METHODS.get(f.attr)
            if share is not None and node.args and isinstance(node.args[0], ast.Name):
                self.stores.append(
                    _Store(
                        node.args[0],
                        dest,
                        False,
                        _pos(node),
                        tuple(self.loops),
                        self.cur,
                        elements=True,
                    )
                )
            if f.attr in MUTATING_METHODS:
                self._mut(f.value, node)
        if isinstance(f, ast.Name) and f.id[:1].isupper():  # a constructor keeps its arguments
            for a in [*node.args, *(k.value for k in node.keywords)]:
                self._store(a, None, False, node)
        self.generic_visit(node)

    def visit_Return(self, node: ast.Return) -> None:
        if node.value is not None:
            parts = (
                node.value.elts if isinstance(node.value, ast.Tuple | ast.List) else [node.value]
            )
            for p in parts:
                if isinstance(p, ast.Name):
                    self.returns.append((p.id, _pos(node)))
        self.generic_visit(node)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        own = {a.arg for a in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]}
        for n in ast.walk(node.body):  # a captured name is shared with the closure
            if isinstance(n, ast.Name) and n.id not in own:
                self.stores.append(_Store(n, None, False, _pos(node), tuple(self.loops), self.cur))
        self.generic_visit(node)

    def _container_literal(self, node: ast.List | ast.Tuple | ast.Set | ast.Dict) -> None:
        items = node.values if isinstance(node, ast.Dict) else node.elts
        for item in items:
            self._store(item, None, False, node)
        self.generic_visit(node)

    visit_List = visit_Tuple = visit_Set = visit_Dict = _container_literal

    def visit_Assign(self, node: ast.Assign) -> None:
        self.visit(node.value)
        for t in node.targets:
            self._share(node.value, _chain(t)[0], node)
            if isinstance(t, ast.Name):
                self._store(node.value, t.id, True, node)
            elif isinstance(t, ast.Subscript | ast.Attribute):
                dest, _ = _chain(t)
                self._store(node.value, dest, False, node)
                self._mut(t, t)
            self._bind(t, node)
            self.visit(t)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.value is not None:
            self.visit(node.value)
            if isinstance(node.target, ast.Name):
                self._store(node.value, node.target.id, True, node)
            else:
                dest, _ = _chain(node.target)
                self._store(node.value, dest, False, node)
                self._mut(node.target, node.target)
            self._bind(node.target, node)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        self.visit(node.value)
        if isinstance(node.op, ast.Add) and isinstance(node.value, ast.Name):
            dest = _chain(node.target)[0]  # `xs += ys` extends xs with the elements of ys
            self._share(ast.BinOp(left=node.value, op=ast.Add(), right=node.value), dest, node)
        if not isinstance(node.target, ast.Name):
            self._mut(node.target, node.target)
        self.visit(node.target)

    def visit_Delete(self, node: ast.Delete) -> None:
        for t in node.targets:
            self._mut(t, t)
        self.generic_visit(node)

    def visit_For(self, node: ast.For | ast.AsyncFor) -> None:
        self.visit(node.iter)
        self.loops.append(id(node))
        root, _ = _chain(node.iter) if isinstance(node.iter, ast.expr) else (None, 0)
        if isinstance(node.iter, ast.Call) and isinstance(node.iter.func, ast.Attribute):
            root, _ = _chain(node.iter.func.value)  # `d.values()`, `d.items()`
        for n in ast.walk(node.target):
            if isinstance(n, ast.Name):
                self.loop_vars.append((n.id, root))
        self._bind(node.target, node)
        for s in [*node.body, *node.orelse]:
            self.visit(s)
        self.loops.pop()

    visit_AsyncFor = visit_For

    def visit_While(self, node: ast.While) -> None:
        self.loops.append(id(node))
        self.generic_visit(node)
        self.loops.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        return  # nested definitions are lowered on their own

    visit_AsyncFunctionDef = visit_FunctionDef


def _later(ev_pos: Pos, ev_loops: tuple[int, ...], store: _Store, rebound: set[int]) -> bool:
    """Does an event at `ev_pos` run after `store` (in source order, or in the next iteration of a
    loop that holds both and does not rebind the name first)?"""
    if ev_pos > store.pos:
        return True
    return bool((set(ev_loops) & set(store.loops)) - rebound)


def find_hazards(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[int, tuple[str, bool]]:
    """`id(Name node)` -> (reason, only the elements are shared) for every stored name that may be
    observed through an alias."""
    params = {a.arg for a in [*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs]}
    ev = _Events()
    _paths(fn.body, (), ev.paths)
    for s in fn.body:
        ev.visit(s)
    # a `for x in C` whose x is mutated in place mutates the elements of C
    muts = list(ev.muts)
    for var, root in ev.loop_vars:
        if root and any(m.name == var for m in ev.muts):
            muts.append(_Mut(root, 1, min(m.pos for m in ev.muts if m.name == var), ()))
    out: dict[int, tuple[str, bool]] = {}
    for st in ev.stores:
        name = st.node.id
        rebound: set[int] = set()
        for n, pos, loops, path in ev.assigned:
            if n != name:
                continue
            before = pos < st.pos and set(loops) & set(st.loops)  # fresh at each iteration
            after = pos > st.pos and st.path[: len(path)] == path  # unconditionally replaced
            if before or after:
                rebound |= set(loops) & set(st.loops)

        used_later = any(n == name and _later(p, loops, st, rebound) for n, p, loops in ev.reads)

        if st.elements:
            depth_muts = [m for m in muts if m.name in (name, st.dest) and m.depth >= 1]
            if any(_later(m.pos, m.loops, st, rebound) for m in depth_muts):
                out[id(st.node)] = (f"the elements of {name} are shared and then changed", True)
        elif any(m.name == name and _later(m.pos, m.loops, st, rebound) for m in muts):
            out[id(st.node)] = (f"{name} is stored and then changed", False)
        elif (
            st.dest
            and used_later
            and any(
                m.name == st.dest
                and (st.alias or m.depth >= 1)
                and _later(m.pos, m.loops, st, set())
                for m in muts
            )
        ):
            out[id(st.node)] = (
                f"{name} is stored in {st.dest}, which is changed while {name} is used",
                False,
            )
        elif st.dest in params and any(r == name and p > st.pos for r, p in ev.returns):
            out[id(st.node)] = (
                f"{name} is stored in the argument {st.dest} and also returned",
                False,
            )
    return out
