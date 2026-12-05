"""Pre-pass over a function body: which names are mutated, hoisted, or leak from loops."""

from __future__ import annotations

import ast
from collections import Counter, defaultdict
from dataclasses import dataclass, field

MUTATING_METHODS = frozenset(
    [
        "append",
        "extend",
        "insert",
        "pop",
        "remove",
        "clear",
        "sort",
        "reverse",
        "update",
        "setdefault",
        "add",
        "discard",
        "popitem",
    ]
)
Path = tuple[int, ...]


@dataclass
class Analysis:
    mutated: set[str] = field(default_factory=set)  # needs `let mut` (or a by-value `mut` param)
    reassigned: set[str] = field(default_factory=set)  # rebound after the initial binding
    method_mut: set[str] = field(default_factory=set)  # mutated in place (methods, subscripts)
    attr_mut: set[str] = field(default_factory=set)  # attribute assigned
    hoist: set[str] = field(default_factory=set)  # first bound in a nested block, used outside
    leaky_for: set[str] = field(default_factory=set)  # for-loop target read after the loop
    late_bound: set[str] = field(default_factory=set)  # loop targets and reassigned names
    loop_inplace: set[str] = field(default_factory=set)  # loop targets changed in place
    hoist_default: set[str] = field(
        default_factory=set
    )  # hoisted out of a try: needs an initial value


def _root(node: ast.expr) -> str | None:
    while isinstance(node, (ast.Subscript, ast.Attribute)):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


class _Walker:
    def __init__(self, params: set[str]) -> None:
        self.params = params
        self.stores: Counter[str] = Counter()
        self.first: dict[str, Path] = {}
        self.uses: defaultdict[str, list[Path]] = defaultdict(list)
        self.out = Analysis()
        self.for_targets: set[str] = set()
        self._next = 0
        self.try_ids: set[int] = set()
        self.prebound: set[str] = set()  # for targets that were bound before their loop
        self.loop_roots: list[tuple[set[str], str | None]] = []  # (loop targets, list iterated)

    def sub(self, path: Path) -> Path:
        self._next += 1
        return (*path, self._next)

    def try_block(self, path: Path) -> Path:
        inner = self.sub(path)
        self.try_ids.add(inner[-1])
        return inner

    def store(self, name: str, path: Path) -> None:
        self.stores[name] += 1
        self.first.setdefault(name, path)
        self.uses[name].append(path)

    def target(self, node: ast.expr, path: Path) -> None:
        if isinstance(node, ast.Name):
            self.store(node.id, path)
        elif isinstance(node, (ast.Tuple, ast.List)):
            for e in node.elts:
                self.target(e, path)
        elif isinstance(node, ast.Starred):
            self.target(node.value, path)
        else:
            root = _root(node)
            if root:
                (self.out.method_mut if isinstance(node, ast.Subscript) else self.out.attr_mut).add(
                    root
                )
                self.uses[root].append(path)
            self.expr(node, path)

    def expr(self, node: ast.AST | None, path: Path) -> None:
        for n in ast.walk(node) if node is not None else ():
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                self.uses[n.id].append(path)
            elif isinstance(n, ast.NamedExpr):
                self.store(n.target.id, path)
            elif (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and n.func.attr in MUTATING_METHODS
                and (root := _root(n.func.value))
            ):
                self.out.method_mut.add(root)

    def block(self, stmts: list[ast.stmt], path: Path) -> None:
        for s in stmts:
            self.stmt(s, path)

    def stmt(self, s: ast.stmt, path: Path) -> None:
        match s:
            case ast.If() | ast.While():
                self.expr(s.test, path)
                self.block(s.body, self.sub(path))
                self.block(s.orelse, self.sub(path))
            case ast.For() | ast.AsyncFor():
                self.expr(s.iter, path)
                inner = self.sub(path)
                bound = {n.id for n in ast.walk(s.target) if isinstance(n, ast.Name)}
                for name in bound & (set(self.stores) | self.params):  # the loop re-assigns it
                    self.out.reassigned.add(name)
                    self.prebound.add(name)
                self.target(s.target, inner)
                src = (
                    s.iter.func.value
                    if isinstance(s.iter, ast.Call) and isinstance(s.iter.func, ast.Attribute)
                    else s.iter
                )
                self.loop_roots.append((bound, _root(src)))
                self.for_targets |= {n.id for n in ast.walk(s.target) if isinstance(n, ast.Name)}
                self.block(s.body, inner)
                self.block(s.orelse, self.sub(path))
            case ast.Assign():
                self.expr(s.value, path)
                for t in s.targets:
                    self.target(t, path)
            case ast.AnnAssign():
                self.expr(s.value, path)
                if s.value is not None:
                    self.target(s.target, path)
            case ast.AugAssign():
                self.expr(s.value, path)
                self.expr(s.target, path)
                self.target(s.target, path)
                if isinstance(s.target, ast.Name):
                    self.out.reassigned.add(s.target.id)
            case ast.Match():
                self.expr(s.subject, path)
                for case in s.cases:
                    inner = self.sub(path)
                    for n in ast.walk(case.pattern):
                        for name in (getattr(n, "name", None), getattr(n, "rest", None)):
                            if isinstance(name, str):
                                self.store(name, inner)
                    self.expr(case.guard, inner)
                    self.block(case.body, inner)
            case ast.Try() | ast.TryStar():
                self.block(s.body, self.try_block(path))
                for h in s.handlers:
                    inner = self.try_block(path)
                    if h.name:
                        self.store(h.name, inner)
                    self.expr(h.type, inner)
                    self.block(h.body, inner)
                self.block(s.orelse, self.try_block(path))
                self.block(s.finalbody, self.try_block(path))
            case ast.With() | ast.AsyncWith():
                for item in s.items:
                    self.expr(item.context_expr, path)
                self.block(s.body, self.sub(path))
            case ast.Delete():
                for t in s.targets:
                    self.target(t, path)
            case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
                pass
            case _:
                self.expr(s, path)


def analyze(fn: ast.FunctionDef | ast.AsyncFunctionDef, params: set[str]) -> Analysis:
    w = _Walker(params)
    w.block(fn.body, ())
    out = w.out
    for name, count in w.stores.items():
        if count >= (1 if name in params else 2):
            out.reassigned.add(name)
        first = w.first[name]
        outside = any(u[: len(first)] != first for u in w.uses[name])
        if name in params or not outside:
            continue
        leaks = name in w.for_targets and name not in w.prebound
        (out.leaky_for if leaks else out.hoist).add(name)
        if name not in w.for_targets and any(p in w.try_ids for p in first):
            out.hoist_default.add(name)  # rustc cannot see that a break skips the assignment
    changed = True
    while changed:  # `for a in xs: a.n = 1` changes the elements of xs
        changed = False
        for targets, root in w.loop_roots:
            if root and root not in out.method_mut and targets & (out.method_mut | out.attr_mut):
                out.method_mut.add(root)
                changed = True
    out.mutated = out.reassigned | out.method_mut | out.attr_mut
    out.late_bound = out.reassigned | w.for_targets
    out.loop_inplace = w.for_targets & (out.method_mut | out.attr_mut)
    return out
