"""Hoist `:=` out of a condition into preceding `let` bindings (evaluation order preserved)."""

from __future__ import annotations

import ast
import copy


class _Hoister(ast.NodeTransformer):
    def __init__(self) -> None:
        self.found: list[tuple[str, ast.expr]] = []
        self.blocked = False

    def visit_NamedExpr(self, node: ast.NamedExpr) -> ast.AST:
        value = self.visit(node.value)
        self.found.append((node.target.id, value))
        return ast.copy_location(ast.Name(id=node.target.id, ctx=ast.Load()), node)

    def _guarded(self, node: ast.AST) -> ast.AST:
        """Operands that may not run (short-circuit, lambda, comprehension) cannot be hoisted."""
        if any(isinstance(n, ast.NamedExpr) for n in ast.walk(node)):
            self.blocked = True
        return node

    def visit_BoolOp(self, node: ast.BoolOp) -> ast.AST:
        node.values[0] = self.visit(node.values[0])
        for i in range(1, len(node.values)):
            self._guarded(node.values[i])
        return node

    def visit_IfExp(self, node: ast.IfExp) -> ast.AST:
        node.test = self.visit(node.test)
        self._guarded(node.body)
        self._guarded(node.orelse)
        return node

    def visit_Lambda(self, node: ast.Lambda) -> ast.AST:
        return self._guarded(node)

    def visit_ListComp(self, node: ast.ListComp) -> ast.AST:
        return self._guarded(node)

    def visit_SetComp(self, node: ast.SetComp) -> ast.AST:
        return self._guarded(node)

    def visit_DictComp(self, node: ast.DictComp) -> ast.AST:
        return self._guarded(node)

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> ast.AST:
        return self._guarded(node)


def hoist_walrus(test: ast.expr) -> tuple[list[tuple[str, ast.expr]], ast.expr] | None:
    """(bindings, rewritten test), or None when a walrus sits where it cannot be hoisted."""
    if not any(isinstance(n, ast.NamedExpr) for n in ast.walk(test)):
        return [], test
    h = _Hoister()
    new = h.visit(copy.deepcopy(test))
    return None if h.blocked else (h.found, new)
