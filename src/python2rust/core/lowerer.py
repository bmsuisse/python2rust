"""Lowering base: scopes and the value-conversion helpers every expression lowering uses.

Conventions: Python values are modelled as owned Rust values. A place (variable, field, index)
is cloned when moved; parameters that are obviously read-only arrive as `&str`/`&[T]`/`&T`.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass

from .context import Ctx
from .names import mangle, snake
from .rtypes import (
    BOOL, FLOAT, INT, STR, UNIT, UNKNOWN, VALUE, RE, RType, T, arg, is_copy,
)  # fmt: skip
from .types import TypeMapper

SIMPLE_LOCAL = re.compile(r"[a-z_][a-z0-9_]*")


class Unsupported(Exception):
    """Raised by lowering code; the nearest expression or statement becomes a todo!()."""

    def __init__(self, code: str, construct: str, node: ast.AST | None = None, hint: str | None = None):
        super().__init__(construct)
        self.code, self.construct, self.node, self.hint = code, construct, node, hint


@dataclass
class Var:
    rust: str
    ty: RType
    ref: str = ""


def local_name(py_name: str) -> str:
    return mangle(py_name) if SIMPLE_LOCAL.fullmatch(py_name) else snake(py_name)


class Lowerer:
    def __init__(self, ctx: Ctx, mapper: TypeMapper, ret: RType = UNIT) -> None:
        self.ctx = ctx
        self.mapper = mapper
        self.ret = ret
        self.frames: list[dict[str, Var]] = [{}]
        self.mutated: set[str] = set()
        self.hoist: set[str] = set()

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

    def declare(self, name: str, ty: RType, ref: str = "") -> Var:
        var = Var(local_name(name), ty, ref)
        self.frames[-1][name] = var
        return var

    # -- abstract entry points (implemented by the subclasses) ----------------------------
    def expr(self, node: ast.expr) -> RE:
        raise NotImplementedError

    # -- diagnostics ----------------------------------------------------------------------
    def todo_re(self, exc: Unsupported, node: ast.AST) -> RE:
        text = self.ctx.col.todo_expr(exc.code, exc.node or node, exc.construct, hint=exc.hint)
        return RE(text, UNKNOWN)

    # -- value conversions ----------------------------------------------------------------
    def val(self, e: RE) -> RE:
        """Value form of a Copy expression (dereferences borrowed scalars)."""
        if e.ref and is_copy(e.ty):
            return RE(f"*{e.code}", e.ty, atom=False, nonneg=e.nonneg, lit=e.lit)
        return e

    def own(self, e: RE) -> RE:
        """The expression as an owned value (clone or convert borrowed data)."""
        e = self.val(e)
        if e.ref == "&":
            method = {"String": "to_string", "Vec": "to_vec"}.get(e.ty.name, "clone")
            return RE(f"{e.paren()}.{method}()", e.ty, nonneg=e.nonneg, lit=e.lit)
        if e.ref == "&mut" or (e.place and not is_copy(e.ty)):
            return RE(f"{e.paren()}.clone()", e.ty)
        return RE(e.code, e.ty, atom=e.atom, nonneg=e.nonneg, lit=e.lit)

    def ref_of(self, e: RE) -> str:
        """Code that borrows `e` for a `&T` parameter or a lookup key."""
        return e.code if e.ref else f"&{e.paren()}"

    def as_str(self, e: RE) -> str:
        return e.code if e.ref else f"{e.paren()}.as_str()"

    def coerce(self, e: RE, target: RType) -> RE:
        """Owned `e` converted to `target` (Some(..), int -> f64, Literal variant, Value)."""
        if target.unknown:
            return self.own(e)
        if target.name == "Option":
            if e.lit and e.lit[0] == "none":
                return RE("None", target, lit=e.lit)
            if e.ty.name == "Option":
                return self.own(e)
            return RE(f"Some({self.coerce(e, arg(target)).code})", target)
        if target == FLOAT and e.ty == INT:
            if e.lit:
                return RE(f"{e.lit[1]}.0", FLOAT, lit=("float", float(e.lit[1])))  # type: ignore[arg-type]
            return RE(f"{self.val(e).paren()} as f64", FLOAT, atom=False)
        if target.name in self.ctx.lit_enums and e.lit and e.lit[0] == "str":
            variant = self.ctx.lit_enums[target.name].get(e.lit[1])
            if variant:
                return RE(f"{target.name}::{variant}", target)
        if target.name in self.ctx.unions and e.ty != target:
            for vname, vty in self.ctx.unions[target.name]:
                if vty == e.ty:
                    return RE(f"{target.name}::{vname}({self.own(e).code})", target)
        if target.name.startswith(VALUE.name) and not e.ty.name.startswith(VALUE.name) and e.ty.known:
            return RE(f"serde_json::json!({self.own(e).code})", VALUE)
        return self.own(e)

    def truthy(self, e: RE, node: ast.AST | None = None) -> RE:
        """Python truthiness of `e` as a Rust bool expression."""
        ty, e = e.ty, self.val(e)
        if ty == BOOL:
            return e
        code = e.paren()
        if ty == INT:
            return RE(f"{code} != 0", BOOL, atom=False)
        if ty == FLOAT:
            return RE(f"{code} != 0.0", BOOL, atom=False)
        if ty.name in ("String", "Vec", "HashMap", "HashSet"):
            return RE(f"!{code}.is_empty()", BOOL, atom=False)
        if ty.name == "Option":
            return RE(self._opt_truthy(e, arg(ty)), BOOL)
        if ty.name.startswith(VALUE.name):
            return RE(f"py::truthy({self.ref_of(e)})", BOOL)
        if ty.name == "tuple" or (ty.known and ty.name not in ("Iter", "()")):
            return RE("true", BOOL)
        if ty == UNIT:
            return RE("false", BOOL)
        raise Unsupported("PY2RS036", "truthiness of a value with unknown type", node)

    def _opt_truthy(self, e: RE, inner: RType) -> str:
        code = e.paren()
        if inner == STR:
            return f"{code}.as_deref().is_some_and(|s| !s.is_empty())"
        if inner in (INT, FLOAT, BOOL):
            test = {INT: "*v != 0", FLOAT: "*v != 0.0", BOOL: "*v"}[inner]
            return f"{code}.is_some_and(|v| {test})"
        if inner.name in ("Vec", "HashMap", "HashSet"):
            return f"{code}.as_ref().is_some_and(|v| !v.is_empty())"
        return f"{code}.is_some()"

    def as_iter(self, e: RE, node: ast.AST | None = None) -> RE:
        """`e` as a Rust iterator yielding owned items."""
        ty = e.ty
        if ty.name in ("Iter", "Range"):
            return RE(e.code, T("Iter", arg(ty)), atom=e.atom)
        if ty.name in ("Vec", "HashSet"):
            if e.ref or e.place:
                return RE(f"{e.paren()}.iter().cloned()", T("Iter", arg(ty)))
            return RE(f"{e.paren()}.into_iter()", T("Iter", arg(ty)))
        if ty.name == "HashMap":
            return RE(f"{e.paren()}.keys().cloned()", T("Iter", arg(ty)))
        if ty == STR:
            return RE(f"{e.paren()}.chars().map(|c| c.to_string())", T("Iter", STR))
        raise Unsupported("PY2RS004", f"iteration over a value of type {ty.rust()}", node)
