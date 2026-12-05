"""Function items: signature conventions (borrow or own), bodies, decorators, review flags."""

from __future__ import annotations

import ast
import re

from . import ir
from .analysis import Analysis
from .context import Ctx, FuncSig, ParamSig
from .diagnostics import rust_escape
from .lowerer import Var, local_name
from .names import is_private, snake
from .rtypes import STR, UNIT, VALUE, RType, T, arg
from .stmts import StmtLowerer
from .types import TypeMapper

BORROWED = {"String", "Vec", "HashMap", "HashSet"}
MUTABLE_DEFAULTS = (ast.List, ast.Dict, ast.Set)


def item_todo(ctx: Ctx, code: str, node: ast.AST, construct: str, kind: str = "item") -> ir.Raw:
    """A TODO in item position: Rust has no todo!() there, so it is a line comment."""
    marker = ctx.col.todo(code, node, construct, kind=kind)
    return ir.Raw([f'// todo!("{rust_escape(marker)}")'])


def _param_type(ctx: Ctx, mapper: TypeMapper, node: ast.arg, fn: str) -> RType:
    if node.annotation is None:
        marker = ctx.col.todo("PY2RS006", node, f"missing annotation for parameter {node.arg}", kind="type")
        return T(f"{VALUE.name} /* {marker} */")
    return mapper.map(node.annotation, f"{fn}_{node.arg}")


def _convention(ctx: Ctx, name: str, ty: RType, ana: Analysis) -> str:
    """How a parameter is passed: "" by value, "&" shared borrow, "&mut" mutable borrow."""
    if name in ana.reassigned and name not in ana.method_mut:
        return ""
    is_model = ctx.model_by_rust(ty.name) is not None
    if ty.name in BORROWED or is_model:
        if name in ana.method_mut or (is_model and name in ana.attr_mut):
            return "&mut"
        return "&"
    return ""


def rust_param_type(ty: RType, conv: str) -> str:
    if conv == "&mut":
        return f"&mut {ty.rust()}"
    if conv == "&":
        if ty == STR:
            return "&str"
        return f"&[{arg(ty).rust()}]" if ty.name == "Vec" else f"&{ty.rust()}"
    return ty.rust()


def build_sig(ctx: Ctx, mapper: TypeMapper, node: ast.FunctionDef | ast.AsyncFunctionDef, ana: Analysis) -> FuncSig:
    a = node.args
    positional = a.posonlyargs + a.args
    defaults: list[ast.expr | None] = [None] * (len(positional) - len(a.defaults)) + list(a.defaults)
    params: list[ParamSig] = []
    entries = [(p, d, "pos") for p, d in zip(positional, defaults)]
    entries += [(p, d, "kwonly") for p, d in zip(a.kwonlyargs, a.kw_defaults)]
    for p, default, kind in entries:
        ty = _param_type(ctx, mapper, p, node.name)
        conv = _convention(ctx, p.arg, ty, ana)
        params.append(ParamSig(p.arg, local_name(p.arg), ty, conv, default, kind, p.arg in ana.mutated and not conv))
        if isinstance(default, MUTABLE_DEFAULTS):
            ctx.col.diag("PY2RS033", p, f"mutable default for {p.arg}", construct=p.arg)
    for var, kind, wrap in ((a.vararg, "vararg", "Vec"), (a.kwarg, "kwarg", "HashMap")):
        if var is None:
            continue
        inner = _param_type(ctx, mapper, var, node.name)
        ty = T("Vec", inner) if wrap == "Vec" else T("HashMap", STR, inner)
        params.append(ParamSig(var.arg, local_name(var.arg), ty, "", None, kind))
        ctx.col.diag("PY2RS015", var, f"{'*' if kind == 'vararg' else '**'}{var.arg} became {ty.rust()}", construct=var.arg)
    if any(d is not None for _, d, _ in entries):
        ctx.col.diag("PY2RS016", node, f"{node.name}() has default arguments", severity="info", construct=node.name)
    return FuncSig(node.name, snake(node.name), params, _return_type(ctx, mapper, node))


def _return_type(ctx: Ctx, mapper: TypeMapper, node: ast.FunctionDef | ast.AsyncFunctionDef) -> RType:
    if node.returns is not None:
        return mapper.map(node.returns, f"{node.name}_result")
    returns_value = any(
        isinstance(n, ast.Return) and n.value is not None and not (isinstance(n.value, ast.Constant) and n.value.value is None)
        for n in ast.walk(node)
    )
    if not returns_value:
        return UNIT
    marker = ctx.col.todo("PY2RS006", node, f"missing return annotation for {node.name}()", kind="type")
    return T(f"{VALUE.name} /* {marker} */")


def _is_generator(node: ast.FunctionDef | ast.AsyncFunctionDef) -> ast.AST | None:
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


def lower_function(
    ctx: Ctx,
    mapper: TypeMapper,
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    sig: FuncSig,
    ana: Analysis,
    ) -> list[ir.Item]:
    first_todo = len(ctx.col.todos)
    items: list[ir.Item] = [item_todo(ctx, "PY2RS014", d, f"decorator @{ast.unparse(d)}", "decorator") for d in node.decorator_list]
    doc: list[str] = []
    body_nodes = node.body
    if body_nodes and isinstance(body_nodes[0], ast.Expr) and isinstance(body_nodes[0].value, ast.Constant) and isinstance(body_nodes[0].value.value, str):
        doc = [ln.rstrip() for ln in body_nodes[0].value.value.strip().splitlines()]
        body_nodes = body_nodes[1:]
    gen = _is_generator(node)
    if isinstance(node, ast.AsyncFunctionDef):
        marker = ctx.col.todo("PY2RS011", node, f"async def {node.name}", kind="async")
        lines = [f'todo!("{rust_escape(marker)}")']
    elif gen is not None:
        marker = ctx.col.todo("PY2RS027", gen, f"generator {node.name}", kind="stmt")
        lines = [f'todo!("{rust_escape(marker)}")']
    else:
        lines = _body(ctx, mapper, node, body_nodes, sig, ana)
    params = [ir.Param(p.rust, rust_param_type(p.ty, p.conv), p.mutable) for p in sig.params]
    items.append(
        ir.Function(
            sig.rust, params, sig.ret.rust(), lines, doc, "" if is_private(node.name) else "pub ",
            isinstance(node, ast.AsyncFunctionDef),
        )
    )
    reason = review_reason(ctx, node)
    if reason:
        ctx.col.diag("PY2RS030", node, f"{node.name}: {reason}", severity="info", construct=node.name)
        for t in ctx.col.todos[first_todo:]:
            t.review_reason = reason
    return items


def _body(ctx: Ctx, mapper: TypeMapper, node: ast.FunctionDef | ast.AsyncFunctionDef, body: list[ast.stmt], sig: FuncSig, ana: Analysis) -> list[str]:
    lw = StmtLowerer(ctx, mapper, sig.ret)
    lw.mutated, lw.hoist, lw.leaky = ana.mutated, ana.hoist, ana.leaky_for
    for p in sig.params:
        lw.frames[0][p.name] = Var(p.rust, p.ty, p.conv)
    lines = lw.block(body, tail=True, after=body[0].lineno - 1 if body else node.lineno)
    decls = []
    for name, var in lw.hoisted.items():
        note = f": {var.ty.rust()}" if var.ty.name != "?" else ""
        decls.append(f"let mut {var.rust}{note};")
    return decls + lines
