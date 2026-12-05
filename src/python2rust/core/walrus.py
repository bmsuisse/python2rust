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
        node.values[1:] = [self._guarded(v) for v in node.values[1:]]
        return node

    def visit_IfExp(self, node: ast.IfExp) -> ast.AST:
        node.test = self.visit(node.test)
        self._guarded(node.body)
        self._guarded(node.orelse)
        return node

    visit_Lambda = visit_ListComp = visit_SetComp = visit_DictComp = visit_GeneratorExp = _guarded  # type: ignore[assignment]


def hoist_walrus(test: ast.expr) -> tuple[list[tuple[str, ast.expr]], ast.expr] | None:
    """(bindings, rewritten test), or None when a walrus sits where it cannot be hoisted."""
    if not any(isinstance(n, ast.NamedExpr) for n in ast.walk(test)):
        return [], test
    h = _Hoister()
    new = h.visit(copy.deepcopy(test))
    return None if h.blocked else (h.found, new)
