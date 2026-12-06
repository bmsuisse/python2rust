"""Function items: signatures (owned parameters, `&mut` only for in-place mutation), bodies, review flags."""

from __future__ import annotations

import ast
import re

from ..frontend.names import fn_name
from ..ir import nodes as ir
from ..ir.rtypes import MAP, SET, STR, UNIT, RType, T
from ..ir.types import TypeMapper
from ..passes import ownership
from ..passes.aliasing import find_hazards
from ..passes.analysis import Analysis
from ..passes.devirt import find_plain
from . import fastapi as fastapi_lower
from .context import Ctx, FuncSig, ParamSig
from .lowerer import NotFresh, Unsupported, Var, local_name
from .stmts import StmtLowerer

DEFAULTABLE = {"String", "i64", "f64", "bool", "Vec", "IndexMap", "IndexSet", "Option"}
MUTABLE_DEFAULTS = (ast.List, ast.Dict, ast.Set)
Func = ast.FunctionDef | ast.AsyncFunctionDef


def todo_item(
    ctx: Ctx, code: str, node: ast.AST, construct: str, kind: str = "item"
) -> ir.TodoItem:
    """A TODO in item position: Rust has no todo!() there, so it is rendered as a line comment."""
    return ir.TodoItem(
        marker=ctx.col.todo(code, node, construct, kind=kind), span=ir.span_of(node, ctx.col.file)
    )


def convention(ctx: Ctx, name: str, ty: RType, ana: Analysis) -> str:
    """How a parameter is passed: "" by value, "&mut" when the body mutates it in place."""
    if ty.name in ("sqlx::PgConnection", "postgres::Client"):
        return "&mut"
    if ctx.cfg.shared != "off":
        return ""  # objects are handles: the callee gets a clone of the handle, not a &mut
    if name in ana.reassigned and name not in ana.method_mut:
        return ""
    if name in ana.method_mut and ty.name in ("Vec", MAP, SET):
        return "&mut"
    if name in ana.attr_mut and ctx.model_by_rust(ty.name) is not None:
        return "&mut"
    return ""


def build_sig(ctx: Ctx, mapper: TypeMapper, node: Func, ana: Analysis) -> FuncSig:
    """The Rust signature; raises Unsupported (the function becomes a TODO) when an annotation is missing."""
    a = node.args
    positional = a.posonlyargs + a.args
    defaults: list[ast.expr | None] = [None] * (len(positional) - len(a.defaults)) + list(
        a.defaults
    )
    entries = [(p, d, "pos") for p, d in zip(positional, defaults, strict=False)]
    entries += [(p, d, "kwonly") for p, d in zip(a.kwonlyargs, a.kw_defaults, strict=False)]
    missing = [p.arg for p, _, _ in entries if p.annotation is None]
    missing += [v.arg for v in (a.vararg, a.kwarg) if v is not None and v.annotation is None]
    if missing or (node.returns is None and _returns_value(node)):
        what = f"parameter {missing[0]}" if missing else "return type"
        raise Unsupported("PY2RS006", f"missing annotation for {what} of {node.name}()", node)
    params: list[ParamSig] = []
    for p, default, kind in entries:
        ty = mapper.map(p.annotation, f"{node.name}_{p.arg}")
        conv = convention(ctx, p.arg, ty, ana)
        params.append(
            ParamSig(
                p.arg, local_name(p.arg), ty, conv, default, kind, p.arg in ana.mutated and not conv
            )
        )
        if isinstance(default, MUTABLE_DEFAULTS):
            if p.arg in ana.method_mut or p.arg in ana.attr_mut:  # Python shares it across calls
                raise Unsupported(
                    "PY2RS033", f"mutable default {p.arg} is shared across calls and mutated", p
                )
            ctx.col.diag(
                "PY2RS033",
                p,
                f"mutable default for {p.arg} is never mutated",
                severity="info",
                construct=p.arg,
            )
    for var, kind in ((a.vararg, "vararg"), (a.kwarg, "kwarg")):
        if var is None:
            continue
        inner = mapper.map(var.annotation, f"{node.name}_{var.arg}")
        ty = T("Vec", inner) if kind == "vararg" else T(MAP, STR, inner)
        params.append(ParamSig(var.arg, local_name(var.arg), ty, "", None, kind))
        ctx.col.diag(
            "PY2RS015",
            var,
            f"{'*' if kind == 'vararg' else '**'}{var.arg} became {ty.rust()}",
            construct=var.arg,
        )
    if any(d is not None for _, d, _ in entries):
        ctx.col.diag(
            "PY2RS016",
            node,
            f"{node.name}() has default arguments",
            severity="info",
            construct=node.name,
        )
    ret = mapper.map(node.returns, f"{node.name}_result") if node.returns is not None else UNIT
    rust_name = fn_name(node.name)
    if rust_name != node.name:
        ctx.col.diag(
            "PY2RS051",
            node,
            f"function {node.name} is named {rust_name} in Rust",
            severity="info",
            construct=node.name,
        )
    return FuncSig(
        node.name, rust_name, params, ret, is_async=isinstance(node, ast.AsyncFunctionDef)
    )


def _returns_value(node: Func) -> bool:
    return any(
        isinstance(n, ast.Return)
        and n.value is not None
        and not (isinstance(n.value, ast.Constant) and n.value.value is None)
        for n in ast.walk(node)
    )


def _is_generator(node: Func) -> ast.AST | None:
    stack: list[ast.AST] = list(node.body)
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.Yield, ast.YieldFrom)):
            return n
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            stack.extend(ast.iter_child_nodes(n))
    return None


def review_reason(ctx: Ctx, node: ast.AST) -> str | None:
    text = ast.get_source_segment(ctx.col.source, node) or ""
    for pattern in ctx.cfg.review_patterns:
        try:
            if re.search(pattern, text):
                return f"matches review pattern {pattern}"
        except re.error:
            continue
    return None


def docstring(body: list[ast.stmt]) -> tuple[list[str], list[ast.stmt]]:
    first = body[0] if body else None
    if (
        isinstance(first, ast.Expr)
        and isinstance(first.value, ast.Constant)
        and isinstance(first.value.value, str)
    ):
        return [ln.rstrip() for ln in first.value.value.strip().splitlines()], body[1:]
    return [], body


def lower_function(
    ctx: Ctx, mapper: TypeMapper, node: Func, sig: FuncSig, ana: Analysis
) -> list[ir.Item]:
    first_todo = len(ctx.col.todos)
    items: list[ir.Item] = []
    operation, unhandled_decorators, route_todos = fastapi_lower.extract_route(
        ctx, node, sig, mapper
    )
    # A decorator's effect is not translated: the TODO is the first statement of the body, so
    # calling the function reaches it (deleting it accepts the undecorated behaviour).
    decorators = [
        ir.TodoS(ctx.col.todo("PY2RS014", d, f"decorator @{ast.unparse(d)}", kind="decorator"))
        for d in unhandled_decorators
    ]
    doc, body_nodes = docstring(node.body)
    gen = _is_generator(node)
    body: list[ir.RStmt]
    if gen is not None:
        body = [ir.TodoS(ctx.col.todo("PY2RS027", gen, f"generator {node.name}"))]
    else:
        body = _body_devirt(ctx, mapper, node, body_nodes, sig, ana)
    body = [*decorators, *route_todos, *body]
    params = [
        ir.Param(p.rust, T("&mut", p.ty) if p.conv == "&mut" else p.ty, p.mutable)
        for p in sig.params
    ]
    ret = T("Result", sig.ret, T("rt::PyError")) if sig.fallible else sig.ret
    fn = ir.Function(
        sig.rust, params, ret, body, doc, "pub ",
        isinstance(node, ast.AsyncFunctionDef), operation=operation, span=ir.span_of(node, ctx.col.file),
    )  # fmt: skip
    ownership.apply(fn)
    items.append(fn)
    reason = review_reason(ctx, node)
    if reason:
        ctx.col.diag(
            "PY2RS030", node, f"{node.name}: {reason}", severity="info", construct=node.name
        )
        for t in ctx.col.todos[first_todo:]:
            if not t.review_reason:
                t.review_reason = reason
    return items


def _body_devirt(
    ctx: Ctx,
    mapper: TypeMapper,
    node: Func,
    body: list[ast.stmt],
    sig: FuncSig,
    ana: Analysis,
) -> list[ir.RStmt]:
    """Lower the body with the locals that need no handle as plain values; a local assigned
    something that may be shared goes back to a handle and the body is lowered again."""
    plain = (
        find_plain(
            node,
            (ctx.sigs.keys() | ctx.imports.keys() | ctx.consts.keys() | ctx.models.keys()),
        )
        - ana.hoist
        if ctx.cfg.shared != "off" and ctx.cfg.devirtualize
        else set()
    )
    while True:
        snap = ctx.col.snapshot()
        try:
            return _body(ctx, mapper, node, body, sig, ana, plain)
        except NotFresh as retry:
            ctx.col.restore(snap)
            plain = plain - {retry.name}


def _body(
    ctx: Ctx,
    mapper: TypeMapper,
    node: Func,
    body: list[ast.stmt],
    sig: FuncSig,
    ana: Analysis,
    plain: set[str],
) -> list[ir.RStmt]:
    lw = StmtLowerer(ctx, mapper, sig.ret)
    lw.plain_py = plain
    lw.mutated, lw.hoist, lw.leaky = ana.mutated, ana.hoist, ana.leaky_for
    lw.container_mut = ana.method_mut | ana.attr_mut
    lw.reassigned = ana.reassigned
    lw.late_bound = ana.late_bound
    lw.loop_inplace = set() if lw.shared else ana.loop_inplace
    lw.alias_hazards = {} if lw.shared else find_hazards(node)
    lw.fallible = sig.fallible
    if sig.propagates:  # a caller catches these: they are Results here even outside a try
        lw.catch_stack.append(set(sig.propagates))
    for p in sig.params:
        lw.frames[0][p.name] = Var(p.rust, T("&mut", p.ty) if p.conv == "&mut" else p.ty)
    stmts = lw.block(body, tail=True, after=body[0].lineno - 1 if body else node.lineno)
    decls: list[ir.RStmt] = []
    for py_name, var in lw.hoisted.items():
        ty = var.ty if var.ty.name != "?" else None
        init = None
        if py_name in ana.hoist_default and var.ty.name in DEFAULTABLE:
            init = ir.Call(func=ir.Path(path="Default::default"), ty=var.ty)
        elif py_name in ana.hoist_default:  # rustc cannot prove it is assigned on every path
            what = f"{py_name} is assigned in a try block and read after a handler falls through"
            init = ir.TodoX(marker=ctx.col.todo("PY2RS012", node, what))
        decls.append(ir.Let(ir.PVar(var.rust, True), ty, init))
    done: list[ir.RStmt] = []
    if sig.ret == UNIT:
        if sig.fallible:  # falling off the end of a fallible function is `Ok(())`
            ok_unit = ir.Call(func=ir.Path(path="Ok"), args=[ir.Lit(kind="unit")])
            done.append(ir.Return(ok_unit, tail=True))
    elif not (stmts and isinstance(stmts[-1], ir.Return)):
        done.append(_fall_off_end(lw, sig, node))
    return decls + stmts + done


def _fall_off_end(lw: StmtLowerer, sig: FuncSig, node: Func) -> ir.RStmt:
    """Python returns None when a function body ends without `return`."""
    if sig.ret.name == "Option":
        none = ir.Lit(kind="none", ty=sig.ret)
        return ir.Return(lw._ok(none) if sig.fallible else none, tail=True)
    text = f"{node.name}: the body ended without a return"
    return ir.ExprS(ir.Macro(name="unreachable", template=text))
