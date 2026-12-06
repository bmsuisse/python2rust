"""Ownership pass: insert `.clone()` / `.to_string()` wherever a place is moved out.

Lowering emits plain places (`xs`, `p.name`, `xs[i]`). This pass walks each function once and
decides, from the parent node, whether a use moves (MOVE) or only borrows (BORROW).
"""

from __future__ import annotations

from ..ir import nodes as ir
from ..ir.rtypes import NOT_CLONED, SHARED, STR, is_copy, is_ref, peel


def _needs_clone(ty) -> bool:
    if ty.name.startswith("impl "):  # a closure parameter is passed on, never cloned
        return False
    if peel(ty).name in NOT_CLONED:
        return False
    return is_ref(ty) or not is_copy(ty)


def _moved_value(e: ir.RExpr) -> ir.RExpr:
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


MUTATING = frozenset(
    [
        "push",
        "push_back",
        "push_front",
        "insert",
        "pop",
        "remove",
        "clear",
        "sort",
        "sort_by",
        "sort_by_key",
        "sort_unstable",
        "reverse",
        "truncate",
        "push_str",
        "insert_str",
        "extend",
        "extend_from_slice",
        "drain",
        "append",
        "retain",
        "retain_mut",
        "swap",
        "swap_remove",
        "shift_remove",
        "swap_remove_index",
        "shift_insert",
        "entry",
        "get_mut",
        "iter_mut",
        "values_mut",
        "last_mut",
        "first_mut",
        "dedup",
        "rotate_left",
        "rotate_right",
        "split_off",
        "resize",
        "insert_full",
        "pop_front",
        "pop_back",
        "or_insert",
        "or_insert_with",
        "or_default",
    ]
)


def mark_mut(e: ir.RExpr) -> None:
    """`e` is changed in place: the handle borrow it reads through becomes `borrow_mut()`."""
    if isinstance(e, ir.Borrow):
        e.mut = True
    elif isinstance(e, ir.Index | ir.Attr):
        mark_mut(e.base)
    elif isinstance(e, ir.Deref | ir.Ref | ir.CloneX):
        mark_mut(e.operand)


def _fresh(e: ir.RExpr) -> bool:
    """A value nobody else holds: moving it needs no handle clone."""
    return isinstance(e, ir.Call | ir.Macro | ir.StructLit | ir.Method | ir.TupleX | ir.ArrayX)


def _moved(e: ir.RExpr) -> ir.RExpr:
    """Wrap `e` (a place or const in a moving position) so that it yields an owned value."""
    if isinstance(e, ir.Borrow):  # moving a Python object moves a handle: a clone of the HANDLE
        handle = e.operand
        return handle if _fresh(handle) else ir.CloneX(operand=handle, ty=handle.ty, span=e.span)
    return _moved_value(e)


def expr(e: ir.RExpr, move: bool) -> ir.RExpr:
    match e:
        case ir.Borrow():
            e.operand = expr(e.operand, False)
            return _moved(e) if move else e
        case ir.Attr():
            e.base = expr(e.base, False)
        case ir.Index():
            e.base, e.index = expr(e.base, False), expr(e.index, False)
        case (
            ir.Deref() | ir.Cast() | ir.Un() | ir.Ref() | ir.CloneX() | ir.Question() | ir.AwaitX()
        ):
            e.operand = expr(e.operand, False)
            if isinstance(e, ir.Ref) and e.mut:
                mark_mut(e.operand)
            if isinstance(e, ir.Ref) and isinstance(e.operand, ir.Borrow):
                e.operand.deref = True  # `&*h.borrow()`: a reference to the value, not to the guard
        case ir.Template():  # templates are written for plain values: pass a copy of the value
            e.args = [_value(expr(a, False)) for a in e.args]
        case ir.Call():
            e.func, e.args = expr(e.func, False), [expr(a, True) for a in e.args]
        case ir.Method():
            e.recv, e.args = expr(e.recv, False), [expr(a, True) for a in e.args]
            if e.name in MUTATING or e.mut_recv:
                mark_mut(e.recv)
                if (
                    isinstance(e.recv, ir.Borrow)
                    and any(isinstance(n, ir.Borrow) for a in e.args for n in ir.walk(a))
                ):  # `xs.borrow_mut().push(xs.borrow().len())` would panic: evaluate arguments first
                    return _args_first(e)
        case ir.Macro():
            by_move = e.name in ("vec", "vec_repeat", "json")
            e.args = [
                expr(a, by_move and not (e.name == "vec_repeat" and i == 1))
                for i, a in enumerate(e.args)
            ]
        case ir.Bin():
            e.left, e.right = expr(e.left, False), expr(e.right, False)
            for side in (e.left, e.right):
                if isinstance(side, ir.Borrow):
                    side.deref = True  # operators compare values, not guards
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


def _value(e: ir.RExpr) -> ir.RExpr:
    """The value of a handle expression (a shallow copy), for code that takes plain values."""
    if isinstance(e, ir.Borrow):
        return ir.CloneX(operand=e, ty=e.ty, span=e.span)
    return _moved(e)


def _args_first(call: ir.Method) -> ir.RExpr:
    """`{ let a0 = arg0; ..; recv.method(a0, ..) }`: the arguments borrow before the receiver does."""
    stmts: list[ir.RStmt] = []
    names: list[ir.RExpr] = []
    for i, a in enumerate(call.args):
        name = f"arg_{i}"
        stmts.append(ir.Let(ir.PVar(name), None, a))
        names.append(ir.Var(name=name, ty=a.ty))
    call.args = names
    return ir.BlockX(stmts=stmts, tail=call, ty=call.ty, span=call.span)


def _opt(e: ir.RExpr | None, move: bool) -> ir.RExpr | None:
    return expr(e, move) if e is not None else None


def _has_borrow(e: ir.RExpr) -> bool:
    return any(isinstance(n, ir.Borrow) for n in ir.walk(e))


def block(stmts: list[ir.RStmt]) -> None:
    out: list[ir.RStmt] = []
    for s in stmts:
        out.append(s)
        _statement(s, out)
    stmts[:] = out


def _statement(s: ir.RStmt, out: list[ir.RStmt]) -> None:
    match s:
        case ir.Let():
            s.init = _opt(s.init, True)
        case ir.Assign():
            s.lhs, s.rhs = expr(s.lhs, False), expr(s.rhs, True)
            mark_mut(s.lhs)
            lhs = s.lhs
            if _has_borrow(s.rhs) and (
                _has_borrow(lhs)
                or (
                    isinstance(lhs, ir.Var)
                    and lhs.ty.name == SHARED
                    and any(isinstance(n, ir.Var) and n.name == lhs.name for n in ir.walk(s.rhs))
                )
            ):
                # Finish RHS reads before acquiring a mutable guard or replacing the handle.
                out.insert(len(out) - 1, ir.Let(ir.PVar("rhs"), None, s.rhs))
                s.rhs = ir.Var(name="rhs", ty=s.rhs.ty)
        case ir.ExprS():
            s.expr = expr(s.expr, False)
        case ir.Break():
            s.value = _opt(s.value, True)
        case ir.Return() if (
            isinstance(s.value, ir.Call)
            and isinstance(s.value.func, ir.Path)
            and s.value.func.path == "rt::Shared::new"
            and isinstance(s.value.args[0], ir.Var)
        ):
            pass  # `return plain_local`: the local is moved into its handle, nothing to clone
        case ir.Return():
            keep = isinstance(s.value, ir.Var) and not is_ref(
                s.value.ty
            )  # the function ends: a move is fine
            handle_local = isinstance(s.value, ir.Borrow) and isinstance(s.value.operand, ir.Var)
            s.value = _opt(s.value, not keep)
            if handle_local and isinstance(s.value, ir.CloneX):
                s.value = s.value.operand  # the local dies with the function: move the handle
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
