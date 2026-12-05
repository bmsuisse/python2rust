"""Lowering base: scopes, spans and the value-conversion helpers used by every lowering module.

Lowering never decides clone-or-borrow: it emits plain places and the ownership pass adds
`.clone()` where a place is moved. Types on IR nodes are Rust types (`&mut Vec<T>` for a
mutably borrowed parameter); `peel` strips references when a rule only cares about the value.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass

from ..frontend.names import mangle, snake
from ..ir import nodes as ir
from ..ir.rtypes import (
    BOOL,
    FLOAT,
    INT,
    MAP,
    SET,
    STR,
    UNIT,
    VALUE,
    RType,
    T,
    arg,
    peel,
)  # fmt: skip
from ..ir.types import TypeMapper
from ..passes.raises import is_a, parents
from .context import Ctx

SIMPLE_LOCAL = re.compile(r"[a-z_][a-z0-9_]*")


class Unsupported(Exception):
    """Raised by lowering code; the nearest statement (or item) becomes a todo!()."""

    def __init__(
        self, code: str, construct: str, node: ast.AST | None = None, hint: str | None = None
    ):
        super().__init__(construct)
        self.code, self.construct, self.node, self.hint = code, construct, node, hint


@dataclass
class Var:
    rust: str
    ty: RType


def local_name(py_name: str) -> str:
    return mangle(py_name) if SIMPLE_LOCAL.fullmatch(py_name) else snake(py_name)


def int_lit(value: int) -> ir.Lit:
    return ir.lit("int", value, INT)


def true_lit() -> ir.Lit:
    return ir.lit("bool", True, BOOL)


def not_(e: ir.RExpr) -> ir.Un:
    return ir.Un(op="!", operand=e, ty=BOOL)


def bin_(op: str, a: ir.RExpr, b: ir.RExpr, ty: RType) -> ir.Bin:
    return ir.Bin(op=op, left=a, right=b, ty=ty)


def _is_ref_item(e: ir.RExpr) -> bool:
    """Literals and const/static items are already `&T` in Rust."""
    return (isinstance(e, ir.Lit) and e.kind in ("str", "bytes")) or (
        isinstance(e, ir.Path) and e.borrowed
    )


def is_none(e: ir.RExpr) -> bool:
    return isinstance(e, ir.Lit) and e.kind == "none"


class Lowerer:
    def __init__(self, ctx: Ctx, mapper: TypeMapper, ret: RType = UNIT) -> None:
        self.ctx = ctx
        self.mapper = mapper
        self.ret = ret
        self.frames: list[dict[str, Var]] = [{}]
        self.mutated: set[str] = set()
        self.hoist: set[str] = set()
        self.container_mut: set[str] = set()
        # exception lowering state (see exceptions.py)
        self.fallible = False  # the function returns Result<T, rt::PyError>
        self.try_labels: list[str] = []  # labeled blocks that an error currently breaks out of
        self.catch_stack: list[set[str]] = []  # exception classes caught by enclosing handlers
        self.handlers: list[tuple[str, set[str]]] = []  # (variable, kinds) of the enclosing except
        self.closure_depth = (
            0  # inside a closure (lambda/comprehension): `?` and labels cannot cross
        )
        self.comp_vars: list[set[str]] = []  # variables of the comprehensions being lowered
        self.loop_inplace: set[str] = set()  # loop variables that the body changes in place
        self.alias_hazards: dict[
            int, tuple[str, bool]
        ] = {}  # id(Name) -> why a stored value may be shared
        self.late_bound: set[str] = set()  # names a lambda would read at call time, not creation
        self._labels = 0

    def catches(self, kind: str) -> bool:
        """Is `kind` caught by an enclosing `except` (so the operation may be a Result here)?"""
        table = parents(self.ctx)
        return not self.closure_depth and any(
            is_a(kind, c, table) for caught in self.catch_stack for c in caught
        )

    def question(self, call: ir.RExpr, ty: RType, node: ast.AST) -> ir.RExpr:
        """Propagate the error of a Result-valued `call`: `?`, or a break to the enclosing try."""
        if self.closure_depth:
            raise Unsupported(
                "PY2RS012", "fallible operation inside a closure or comprehension", node
            )
        label = self.try_labels[-1] if self.try_labels else None
        if label is None and not self.fallible:
            raise Unsupported(
                "PY2RS012", "fallible call in a function that cannot return Result", node
            )
        return ir.Question(operand=call, label=label, ty=ty, span=call.span)

    def sp(self, node: ast.AST | None) -> ir.Span | None:
        return ir.span_of(node, self.ctx.col.file)

    # -- scopes ---------------------------------------------------------------------------
    def push(self) -> None:
        self.frames.append({})

    def pop(self) -> None:
        self.frames.pop()

    def lookup(self, name: str) -> Var | None:
        for frame in reversed(self.frames):
            if name in frame:
                return frame[name]
        return None

    def declare(self, name: str, ty: RType) -> Var:
        var = Var(local_name(name), ty)
        self.frames[-1][name] = var
        return var

    def expr(self, node: ast.expr) -> ir.RExpr:
        raise NotImplementedError

    def var(self, v: Var) -> ir.Var:
        return ir.Var(name=v.rust, ty=v.ty)

    # -- conversions ----------------------------------------------------------------------
    def coerce(self, e: ir.RExpr, target: RType, *, promote: bool = False) -> ir.RExpr:
        """`e` converted to `target`: Some(..), int -> f64, Literal variant, untagged union, Value.

        `promote=True` is arithmetic promotion (the result is a float in Python too); otherwise an
        int that becomes a float is a stored value that Python would keep as an int (PY2RS057)."""
        if target.unknown:
            return e
        if target == VALUE and is_none(e):
            return ir.Path(path="serde_json::Value::Null", ty=VALUE, span=e.span)
        if target.name == "Option":
            if is_none(e):
                return ir.Lit(kind="none", ty=target, span=e.span)
            if peel(e.ty).name == "Option":
                return e
            return ir.Call(
                func=ir.Path(path="Some"),
                args=[self.coerce(e, arg(target))],
                ty=target,
                span=e.span,
            )
        ty = peel(e.ty)
        if target.name == "Vec" and isinstance(e, ir.Macro) and e.name == "vec" and e.args:
            return ir.Macro(
                name="vec",
                args=[self.coerce(i, arg(target)) for i in e.args],
                ty=target,
                span=e.span,
            )
        if target == FLOAT and ty == INT:
            if not promote:
                self.ctx.col.drift("PY2RS057", e.span, "an int where a float is annotated")
            if (n := ir.lit_int(e)) is not None:
                return ir.lit("float", float(n), FLOAT, e.span)
            return ir.Cast(operand=e, ty=FLOAT, span=e.span)
        if target.name in self.ctx.lit_enums and isinstance(e, ir.Lit) and e.kind == "str":
            variant = self.ctx.lit_enums[target.name].get(e.value)
            if variant:
                return ir.Path(path=f"{target.name}::{variant}", ty=target, span=e.span)
        if target.name in self.ctx.unions and ty != target:
            for vname, vty in self.ctx.unions[target.name]:
                if vty == ty:
                    return ir.Call(
                        func=ir.Path(path=f"{target.name}::{vname}"),
                        args=[e],
                        ty=target,
                        span=e.span,
                    )
        if target.name.startswith(VALUE.name) and not ty.name.startswith(VALUE.name) and ty.known:
            return ir.Macro(name="json", args=[e], ty=VALUE, span=e.span)
        return e

    def as_str(self, e: ir.RExpr) -> ir.RExpr:
        """`e` (a str) in a `&str` position."""
        if _is_ref_item(e):
            return ir.Ref(operand=e, elide=True, ty=e.ty, span=e.span)
        return ir.method(e, "as_str", ty=STR)

    def ref_of(self, e: ir.RExpr) -> ir.RExpr:
        return ir.Ref(operand=e, elide=_is_ref_item(e), ty=T("&", e.ty), span=e.span)

    def mut_ref(self, e: ir.RExpr) -> ir.RExpr:
        """`&mut e`; an existing `&mut` binding is reborrowed instead of moved."""
        inner = ir.Deref(operand=e, ty=peel(e.ty)) if e.ty.name == "&mut" else e
        return ir.Ref(operand=inner, mut=True, ty=T("&mut", peel(e.ty)), span=e.span)

    def truthy(self, e: ir.RExpr, node: ast.AST | None = None) -> ir.RExpr:
        """Python truthiness of `e` as a Rust bool expression."""
        ty = peel(e.ty)
        if e.ty.name in ("&", "&mut") and ty in (INT, FLOAT, BOOL):
            e = ir.Deref(operand=e, ty=ty)
        if ty == BOOL:
            return e
        if ty == INT:
            return bin_("!=", e, int_lit(0), BOOL)
        if ty == FLOAT:
            return bin_("!=", e, ir.lit("float", 0.0, FLOAT), BOOL)
        if ty.name in ("String", "Vec", MAP, SET):
            return not_(ir.method(e, "is_empty", ty=BOOL))
        if ty.name == "Option":
            return self._opt_truthy(e, arg(ty))
        if ty.name.startswith(VALUE.name):
            return ir.rt("truthy", self.ref_of(e), ty=BOOL)
        if ty == UNIT:
            return ir.lit("bool", False, BOOL)
        if ty.known and ty.name not in ("Iter", "Fn"):
            return true_lit()
        raise Unsupported("PY2RS036", "truthiness of a value with unknown type", node)

    def _opt_truthy(self, e: ir.RExpr, inner: RType) -> ir.RExpr:
        v = ir.Var(name="v", ty=T("&", inner))
        if inner == STR:
            ref = ir.method(e, "as_deref", ty=T("Option", STR))
            test = not_(ir.method(ir.Var(name="s", ty=T("&", STR)), "is_empty", ty=BOOL))
            return ir.method(
                ref, "is_some_and", ir.Closure(params=[ir.PVar("s")], body=test), ty=BOOL
            )
        if inner in (INT, FLOAT, BOOL):
            zero = {INT: int_lit(0), FLOAT: ir.lit("float", 0.0, FLOAT)}.get(inner)
            by_value = ir.Var(
                name="v", ty=inner
            )  # is_some_and consumes the Option: the closure gets T
            body = bin_("!=", by_value, zero, BOOL) if zero else by_value
            return ir.method(
                e, "is_some_and", ir.Closure(params=[ir.PVar("v")], body=body), ty=BOOL
            )
        if inner.name in ("Vec", MAP, SET):
            test = not_(ir.method(v, "is_empty", ty=BOOL))
            as_ref = ir.method(e, "as_ref", ty=T("Option", T("&", inner)))
            return ir.method(
                as_ref, "is_some_and", ir.Closure(params=[ir.PVar("v")], body=test), ty=BOOL
            )
        return ir.method(e, "is_some", ty=BOOL)

    def as_iter(self, e: ir.RExpr, node: ast.AST | None = None) -> ir.RExpr:
        """`e` as a Rust iterator yielding owned items."""
        ty = peel(e.ty)
        if ty.name in ("Iter", "Range"):
            return e
        item = T("Iter", arg(ty))
        if ty.name in ("Vec", SET):
            if ir.is_place(e) or e.ty.name in ("&", "&mut") or _is_ref_item(e):
                return ir.method(ir.method(e, "iter"), "cloned", ty=item)
            return ir.method(e, "into_iter", ty=item)
        if ty.name == MAP:
            return ir.method(ir.method(e, "keys"), "cloned", ty=item)
        if ty == STR:
            c = ir.Var(name="c", ty=T("char"))
            to_s = ir.Closure(params=[ir.PVar("c")], body=ir.method(c, "to_string", ty=STR))
            return ir.method(ir.method(e, "chars"), "map", to_s, ty=T("Iter", STR))
        raise Unsupported("PY2RS004", f"iteration over a value of type {ty.rust()}", node)
