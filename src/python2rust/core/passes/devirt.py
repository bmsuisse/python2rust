"""Devirtualisation: which locals can be plain owned values instead of `Shared` handles.

Handles make Python's reference semantics true by construction. A local list, dict, set or
instance that nobody else can ever hold does not need one: it is assigned once, and every use is
a read or an in-place change through the name itself (never stored, passed to a function that
could keep it, aliased, captured, or iterated while it changes). Such a local lowers to a plain
`Vec<T>` / `IndexMap` / struct, as before handles existed. Whenever the analysis is unsure the
local keeps its handle, so the result is only ever an optimisation.
"""

from __future__ import annotations

import ast

from .analysis import MUTATING_METHODS

# methods whose arguments are only read and whose result never aliases the receiver
READING = (
    frozenset(
        [
            "append",
            "pop",
            "extend",
            "insert",
            "remove",
            "clear",
            "sort",
            "reverse",
            "count",
            "index",
            "copy",
            "get",
            "keys",
            "values",
            "items",
            "add",
            "discard",
            "update",
            "setdefault",
            "popitem",
            "union",
            "intersection",
            "difference",
            "issubset",
            "issuperset",
            "join",
            "startswith",
            "endswith",
        ]
    )
    | MUTATING_METHODS
)
# builtins that only read their argument
READ_CALLS = frozenset(
    [
        "len",
        "sum",
        "sorted",
        "min",
        "max",
        "any",
        "all",
        "list",
        "tuple",
        "set",
        "frozenset",
        "enumerate",
        "zip",
        "reversed",
        "str",
        "repr",
        "bool",
        "dict",
        "print",
    ]
)


def _root(node: ast.expr) -> str | None:
    while isinstance(node, ast.Subscript | ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


class _Uses(ast.NodeVisitor):
    def __init__(self, shadowed: set[str]) -> None:
        self.shadowed = shadowed
        self.stores: dict[str, int] = {}
        self.bad: set[str] = set()
        self.in_loop: set[str] = set()  # loop variables and names bound by comprehensions

    def escape(self, node: ast.AST) -> None:
        """Every name loaded below `node` escapes (it is used in a way we do not understand)."""
        for n in ast.walk(node):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
                self.bad.add(n.id)

    # a name used as the receiver/base/argument of something we understand is fine; any other
    # appearance of a Name in a load context (stored, passed on, returned inside a container...)
    # is an escape. `_check` walks one expression with that rule.
    def _check(self, node: ast.AST, safe: bool = False) -> None:
        if isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load) and not safe:
                self.bad.add(node.id)
            return
        if isinstance(node, ast.Attribute):
            self._check(node.value, True)  # `x.f`, `x.append`: a read through the name
            return
        if isinstance(node, ast.Subscript):
            self._check(node.value, True)
            self._check(node.slice)
            return
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute):
                receiver = f.value
                if f.attr in READING:
                    self._check(receiver, True)
                    for a in [*node.args, *(k.value for k in node.keywords)]:
                        # arguments of reading methods: stored by append/insert/add/setdefault
                        stores = f.attr in ("append", "insert", "add", "setdefault", "appendleft")
                        self._check(
                            a,
                            not stores
                            and f.attr in ("extend", "update", "index", "count", "remove", "join"),
                        )
                else:
                    self._check(receiver, False)
                    self.escape_args(node)
            elif isinstance(f, ast.Name) and f.id in READ_CALLS and f.id not in self.shadowed:
                for a in node.args:
                    self._check(a, True)
                for k in node.keywords:
                    self._check(k.value)
            else:
                self.escape_args(node)
                if not isinstance(f, ast.Name):
                    self._check(f)
            return
        if isinstance(node, ast.Compare):
            self._check(node.left, True)  # `k in x`, `x == y` read both sides
            for c in node.comparators:
                self._check(c, True)
            return
        if isinstance(node, ast.JoinedStr | ast.FormattedValue):
            for c in ast.iter_child_nodes(node):
                self._check(c, True)
            return
        if isinstance(node, ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp):
            for g in node.generators:
                self._check(g.iter, True)
                for cond in g.ifs:
                    self._check(cond)
                for n in ast.walk(g.target):
                    if isinstance(n, ast.Name):
                        self.in_loop.add(n.id)
            elts = [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
            for e in elts:
                self._check(e)
            return
        if isinstance(node, ast.Lambda):
            self.escape(node.body)
            return
        for child in ast.iter_child_nodes(node):
            self._check(child)

    def escape_args(self, call: ast.Call) -> None:
        for a in [*call.args, *(k.value for k in call.keywords)]:
            self.escape(a)

    # -- statements -----------------------------------------------------------------------
    def visit_Assign(self, node: ast.Assign) -> None:
        for t in node.targets:
            if isinstance(t, ast.Name):
                self.stores[t.id] = self.stores.get(t.id, 0) + 1
                if len(node.targets) > 1:
                    self.bad.add(t.id)  # chained: the names share one object
            elif isinstance(t, ast.Tuple | ast.List):
                for n in ast.walk(t):
                    if isinstance(n, ast.Name):
                        self.bad.add(n.id)
            else:
                self._check(t)  # `x[i] = v`, `x.f = v`: a change through the name
        self._check(node.value)  # a name on the right is aliased or stored: an escape

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if isinstance(node.target, ast.Name):
            if node.value is None:
                self.bad.add(node.target.id)
            else:
                self.stores[node.target.id] = self.stores.get(node.target.id, 0) + 1
        else:
            self._check(node.target)
        if node.value is not None:
            self._check(node.value)

    def visit_AugAssign(self, node: ast.AugAssign) -> None:
        if isinstance(node.target, ast.Name):
            self._check(node.value, True)  # `xs += ys` extends xs in place; ints are not candidates
        else:
            self._check(node.target)
            self._check(node.value)

    def visit_Expr(self, node: ast.Expr) -> None:
        self._check(node.value)

    def visit_Return(self, node: ast.Return) -> None:
        if isinstance(node.value, ast.Name):
            return  # moved out of the function
        if node.value is not None:
            self._check(node.value)

    def visit_For(self, node: ast.For | ast.AsyncFor) -> None:
        self._check(node.iter, True)
        for n in ast.walk(node.target):
            if isinstance(n, ast.Name):
                self.in_loop.add(n.id)
        root = _root(node.iter)
        if isinstance(node.iter, ast.Call) and isinstance(node.iter.func, ast.Attribute):
            root = _root(node.iter.func.value)
        if root:  # changing the list while iterating it needs the handle (Python allows it)
            for n in ast.walk(ast.Module(body=node.body, type_ignores=[])):
                if _changes(n, root):
                    self.bad.add(root)
        for s in [*node.body, *node.orelse]:
            self.visit(s)

    visit_AsyncFor = visit_For

    def visit_If(self, node: ast.If) -> None:
        self._check(node.test)
        for s in [*node.body, *node.orelse]:
            self.visit(s)

    def visit_While(self, node: ast.While) -> None:
        self._check(node.test)
        for s in [*node.body, *node.orelse]:
            self.visit(s)

    def visit_With(self, node: ast.With | ast.AsyncWith) -> None:
        for item in node.items:
            self.escape(item.context_expr)
            if item.optional_vars is not None:
                for n in ast.walk(item.optional_vars):
                    if isinstance(n, ast.Name):
                        self.bad.add(n.id)
        for s in node.body:
            self.visit(s)

    def visit_Try(self, node: ast.Try | ast.TryStar) -> None:
        for s in [*node.body, *node.orelse, *node.finalbody]:
            self.visit(s)
        for h in node.handlers:
            for s in h.body:
                self.visit(s)

    visit_TryStar = visit_Try

    def visit_Delete(self, node: ast.Delete) -> None:
        for t in node.targets:
            self._check(t)

    def visit_Raise(self, node: ast.Raise) -> None:
        for e in (node.exc, node.cause):
            if e is not None:
                self.escape(e)

    def visit_Assert(self, node: ast.Assert) -> None:
        self._check(node.test)

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.escape(node)  # a nested definition may capture anything

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.escape(node)

    def generic_visit(self, node: ast.AST) -> None:
        if isinstance(node, ast.stmt):
            self.escape(node)  # a statement kind we do not model: assume the worst
        else:
            super().generic_visit(node)


def _changes(node: ast.AST, name: str) -> bool:
    """Does `node` change `name` in place (method call, item or attribute store, del, +=)?"""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        return node.func.attr in MUTATING_METHODS and _root(node.func.value) == name
    if isinstance(node, ast.Assign | ast.AugAssign | ast.AnnAssign | ast.Delete):
        targets = node.targets if isinstance(node, ast.Assign | ast.Delete) else [node.target]
        return any(not isinstance(t, ast.Name) and _root(t) == name for t in targets) or (
            isinstance(node, ast.AugAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == name
        )
    return False


def find_plain(fn: ast.FunctionDef | ast.AsyncFunctionDef, shadowed: set[str]) -> set[str]:
    """Names of locals that may be lowered to plain values (the lowering still checks that what is
    assigned is a freshly built object)."""
    params = {a.arg for a in [*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs]}
    params |= {a.arg for a in (fn.args.vararg, fn.args.kwarg) if a}
    declared: set[str] = set()
    local = set(params)
    for node in ast.walk(fn):
        if isinstance(node, ast.Global | ast.Nonlocal):
            declared.update(node.names)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            local.add(node.id)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            local.add(node.name)
        elif isinstance(node, ast.Import | ast.ImportFrom):
            local.update(alias.asname or alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            local.add(node.name)
    uses = _Uses(shadowed | local)
    for s in fn.body:
        uses.visit(s)
    return {
        name
        for name, count in uses.stores.items()
        if count == 1
        and name not in uses.bad
        and name not in params
        and name not in uses.in_loop
        and name not in declared
    }
