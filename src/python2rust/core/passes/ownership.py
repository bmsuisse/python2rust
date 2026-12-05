"""Ownership pass: insert `.clone()` / `.to_string()` wherever a place is moved out.

Lowering emits plain places (`xs`, `p.name`, `xs[i]`). This pass walks each function once and
decides, from the parent node, whether a use moves (MOVE) or only borrows (BORROW).
"""

from __future__ import annotations

from ..ir import nodes as ir
from ..ir.rtypes import NOT_CLONED, STR, is_copy, is_ref, peel


def _needs_clone(ty) -> bool:
    if ty.name.startswith("impl "):  # a closure parameter is passed on, never cloned
        return False
    return is_ref(ty) or not (is_copy(ty) or ty.name in NOT_CLONED)


def _moved(e: ir.RExpr) -> ir.RExpr:
    """Wrap `e` (a place or const in a moving position) so that it yields an owned value."""
    ty = peel(e.ty)
    if isinstance(e, ir.Lit):
        return ir.method(e, "to_string", ty=STR) if e.kind == "str" else e
    if isinstance(e, ir.Path):
        if not e.borrowed:
            return e
        name = {"String": "to_string", "Vec": "to_vec"}.get(ty.name, "clone")
        return ir.method(e, name, ty=ty)
    if isinstance(e, (ir.Var, ir.Attr, ir.Index, ir.Deref)) and _needs_clone(e.ty):
        return ir.CloneX(operand=e, ty=ty, span=e.span)
    return e


def expr(e: ir.RExpr, move: bool) -> ir.RExpr:
    match e:
        case ir.Attr():
            e.base = expr(e.base, False)
        case ir.Index():
            e.base, e.index = expr(e.base, False), expr(e.index, False)
        case (
            ir.Deref() | ir.Cast() | ir.Un() | ir.Ref() | ir.CloneX() | ir.Question() | ir.AwaitX()
        ):
            e.operand = expr(e.operand, False)
        case ir.Template():
            e.args = [expr(a, True) for a in e.args]
        case ir.Call():
            e.func, e.args = expr(e.func, False), [expr(a, True) for a in e.args]
        case ir.Method():
            e.recv, e.args = expr(e.recv, False), [expr(a, True) for a in e.args]
        case ir.Macro():
            by_move = e.name in ("vec", "vec_repeat", "json")
            e.args = [
                expr(a, by_move and not (e.name == "vec_repeat" and i == 1))
                for i, a in enumerate(e.args)
            ]
        case ir.Bin():
            e.left, e.right = expr(e.left, False), expr(e.right, False)
        case ir.RangeX():
            e.lo, e.hi = expr(e.lo, False), expr(e.hi, False)
        case ir.Closure():
            e.body = expr(e.body, True)
        case ir.IfX():
            e.cond, e.then, e.other = expr(e.cond, False), expr(e.then, True), expr(e.other, True)
        case ir.BlockX():
            block(e.stmts)
            keep = isinstance(e.tail, ir.Var) and not is_ref(e.tail.ty)  # the block's last use
            e.tail = expr(e.tail, not keep) if e.tail is not None else None
        case ir.TupleX() | ir.ArrayX():
            e.elems = [expr(x, True) for x in e.elems]
        case ir.StructLit():
            e.fields = [(n, expr(v, True)) for n, v in e.fields]
            if e.base is not None:
                e.base = expr(e.base, False)
    return _moved(e) if move else e


def _opt(e: ir.RExpr | None, move: bool) -> ir.RExpr | None:
    return expr(e, move) if e is not None else None


def block(stmts: list[ir.RStmt]) -> None:
    for s in stmts:
        match s:
            case ir.Let():
                s.init = _opt(s.init, True)
            case ir.Assign():
                s.lhs, s.rhs = expr(s.lhs, False), expr(s.rhs, True)
            case ir.ExprS():
                s.expr = expr(s.expr, False)
            case ir.Break():
                s.value = _opt(s.value, True)
            case ir.Return():
                keep = isinstance(s.value, ir.Var) and not is_ref(
                    s.value.ty
                )  # the function ends: a move is fine
                s.value = _opt(s.value, not keep)
            case ir.IfS():
                s.cond = expr(s.cond, False)
                block(s.then)
                block(s.other or [])
            case ir.WhileS():
                s.cond = expr(s.cond, False)
                block(s.body)
            case ir.LoopS():
                block(s.body)
            case ir.ForS():
                s.iter = expr(s.iter, True)
                block(s.body)
            case ir.MatchS():
                s.subject = expr(s.subject, False)
                for arm in s.arms:
                    arm.guard = _opt(arm.guard, False)
                    block(arm.body)


def apply(fn: ir.Function) -> None:
    block(fn.body)
