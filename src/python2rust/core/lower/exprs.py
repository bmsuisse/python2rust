"""Expression lowering: ast.expr -> typed IR expression."""

from __future__ import annotations

import ast
import re

from ..ir import nodes as ir
from ..ir.rtypes import (
    BOOL,
    BYTES,
    FLOAT,
    INT,
    MAP,
    SET,
    SHARED,
    STR,
    UNIT,
    UNKNOWN,
    VALUE,
    RType,
    T,
    arg,
    compatible,
    is_copy,
    is_ref,
    peel,
    trait_name_of,
    unify,
)  # fmt: skip
from ..ir.types import dotted
from . import fstrings
from .lowerer import Lowerer, Unsupported, Var, bin_, int_lit, is_none, not_

I64_MAX = 2**63 - 1
NARROWABLE_INNERS = (STR, INT, FLOAT, BOOL)
ARITH = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*"}
BITS = {ast.BitAnd: "&", ast.BitOr: "|", ast.BitXor: "^", ast.LShift: "<<", ast.RShift: ">>"}
CMP = {ast.Eq: "==", ast.NotEq: "!=", ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">="}
SIMPLE_NODES = (ast.Name, ast.Constant, ast.Attribute)
USIZE, U32 = T("usize"), T("u32")


def nonneg(e: ir.RExpr) -> bool:
    """Structurally known to be >= 0 (literals, len(), sums/products of those)."""
    if isinstance(e, ir.Lit):
        return (ir.lit_int(e) or 0) >= 0 and e.kind == "int"
    if isinstance(e, ir.Cast):
        return isinstance(e.operand, ir.Method) and e.operand.name in ("len", "count")
    return isinstance(e, ir.Bin) and e.op in ("+", "*") and nonneg(e.left) and nonneg(e.right)


def usize(e: ir.RExpr) -> ir.RExpr:
    """A Python count/size operand as usize (negative counts mean zero)."""
    inner = e if nonneg(e) else ir.method(e, "max", int_lit(0), ty=INT)
    return ir.Cast(operand=inner, ty=USIZE)


def _unwrap_non_null(value: ir.RExpr, opt_ty: RType) -> ir.RExpr:
    inner = arg(opt_ty)
    recv = value if is_copy(inner) and not is_ref(value.ty) else ir.CloneX(operand=value, ty=opt_ty)
    return ir.method(
        recv,
        "expect",
        ir.Ref(operand=ir.lit("str", "checked non-None", STR), elide=True),
        ty=inner,
    )


def _merge_format(a: ir.RExpr, b: ir.RExpr) -> ir.Macro:
    tpl_parts: list[str] = []
    args: list[ir.RExpr] = []
    for part in (a, b):
        if isinstance(part, ir.Macro) and part.name == "format" and part.template is not None:
            tpl_parts.append(part.template)
            args.extend(part.args)
        else:
            tpl_parts.append("{}")
            args.append(part)
    return ir.Macro(name="format", args=args, template="".join(tpl_parts), ty=STR)


def cmp_operand(e: ir.RExpr) -> ir.RExpr:
    return ir.Deref(operand=e, ty=peel(e.ty)) if e.ty.name in ("&", "&mut") else e


class ExprLowerer(Lowerer):
    def expr(self, node: ast.expr) -> ir.RExpr:
        handler = getattr(self, f"expr_{type(node).__name__}", None)
        if handler is None:
            raise Unsupported("PY2RS004", f"{type(node).__name__} expression", node)
        out = handler(node)
        if out.span is None:
            out.span = self.sp(node)
        return self.as_view(out) if self.shared else out

    def as_view(self, out: ir.RExpr) -> ir.RExpr:
        """The VALUE of a Python object: `handle.borrow()` for a handle, and a fresh handle around
        a freshly built list/dict/set/instance (so that moving it moves a handle)."""
        if isinstance(out, ir.Borrow):
            return out
        ty = out.ty
        if ty.name == SHARED:
            return ir.Borrow(operand=out, ty=ty.args[0], span=out.span)
        if ty.name in ("&", "&mut") and ty.args and ty.args[0].name == SHARED:
            return ir.Borrow(operand=out, ty=ty.args[0].args[0], span=out.span)
        if ty.name in ("&", "&mut") or not self.mutable_ty(ty):
            return out
        if isinstance(out, ir.Var) and out.name in self.plain:
            return out  # a devirtualised local: the value itself
        inner = self.inner_ty(ty)
        leaves = (
            [out.then, out.other]
            if isinstance(out, ir.IfX)
            else [out.tail]
            if isinstance(out, ir.BlockX)
            else []
        )
        if leaves and all(isinstance(x, ir.Borrow) for x in leaves):
            out.ty = T(SHARED, inner)  # the branches yield handles when moved
            return ir.Borrow(operand=out, ty=inner, span=out.span)
        handle = ir.Call(
            func=ir.Path(path="rt::Shared::new"), args=[out], ty=T(SHARED, inner), span=out.span
        )
        return ir.Borrow(operand=handle, ty=inner, span=out.span)

    def drift(self, code: str, node: ast.AST, what: str) -> None:
        self.ctx.col.drift(code, node, what)

    # -- literals and names ---------------------------------------------------------------
    def expr_Constant(self, node: ast.Constant) -> ir.RExpr:
        v = node.value
        if v is None:
            return ir.Lit(kind="none", ty=T("Option", UNKNOWN))
        if isinstance(v, bool):
            return ir.lit("bool", v, BOOL)
        if isinstance(v, int):
            if v > I64_MAX or v < -I64_MAX - 1:
                raise Unsupported("PY2RS009", "integer literal outside the i64 range", node)
            return ir.lit("int", v, INT)
        if isinstance(v, float):
            return ir.lit("float", v, FLOAT)
        if isinstance(v, str):
            return ir.lit("str", v, STR)
        if isinstance(v, bytes):
            return ir.lit("bytes", v, BYTES)
        raise Unsupported("PY2RS004", f"{type(v).__name__} literal", node)

    def expr_Name(self, node: ast.Name) -> ir.RExpr:
        var = self.lookup(node.id)
        if var:
            hazard = self.alias_hazards.get(id(node))
            if hazard and self._shares_mutable(var.ty, hazard[1]):
                why = hazard[0]
                raise Unsupported(
                    "PY2RS040",
                    f"aliasing: {why}; Python shares the object, Rust would copy it",
                    node,
                )
            value = self.var(var)
            nn = self.non_null.get(node.id)
            if nn is not None and nn is var:
                return _unwrap_non_null(value, var.ty)
            return value
        const = self.ctx.consts.get(node.id)
        if const:
            return ir.Path(path=const.rust, ty=const.ty, borrowed=const.borrowed)
        if node.id == "TYPE_CHECKING":
            return ir.lit("bool", False, BOOL)
        if node.id == "__name__":
            mod = self.ctx.project.module if self.ctx.project else "__main__"
            return ir.lit("str", mod, STR)
        if node.id.startswith("HTTP_") and (m := re.match(r"^HTTP_(\d{3})_", node.id)):
            return ir.lit("int", int(m.group(1)), INT)
        raise Unsupported("PY2RS004", f"unresolved name {node.id}", node)

    def _shares_mutable(self, ty: RType, elements: bool) -> bool:
        """Can a copy of a value of type `ty` (or of its elements) be observed to differ?"""
        ty = peel(ty)
        mutable = ty.name in ("Vec", MAP, SET) or self.ctx.model_by_rust(ty.name) is not None
        if not elements:
            return mutable
        inner = arg(ty, 1) if ty.name == MAP else arg(ty) if ty.args else ty
        return self._shares_mutable(inner, False) if mutable else False

    def expr_Attribute(self, node: ast.Attribute) -> ir.RExpr:
        if isinstance(node.value, ast.Name):
            enum = self.ctx.enums.get(node.value.id)
            if enum and node.attr in enum.members:
                return ir.Path(path=f"{enum.rust}::{enum.members[node.attr]}", ty=T(enum.rust))
            if not self.lookup(node.value.id):
                cls_model = self.ctx.models.get(node.value.id)
                if cls_model and node.attr in cls_model.consts:
                    cname, cty = cls_model.consts[node.attr]
                    return ir.Path(path=f"{cls_model.rust}::{cname}", ty=cty, borrowed=(cty == STR))
                if node.value.id == "status" and (m := re.match(r"^HTTP_(\d{3})_", node.attr)):
                    return ir.lit("int", int(m.group(1)), INT)
            if node.value.id in self.cursors and node.attr == "rowcount":
                _, _, rows_var, _ = self.cursors[node.value.id]
                if rows_var is not None:
                    return ir.Cast(
                        operand=ir.method(
                            ir.Var(name=rows_var, ty=T("Vec", VALUE)), "len", ty=T("usize")
                        ),
                        ty=INT,
                    )
                return int_lit(0)
        name = dotted(node)
        if not self.lookup(name.split(".")[0]) and (value := self._project_value(name)) is not None:
            return value
        entry = self.ctx.library_entry(name)
        if entry and not self.lookup(name.split(".")[0]):
            self.ctx.templates += 1
            return ir.Template(template=entry["rust"], ty=self.ctx.library_type(entry))
        base = self.expr(node.value)
        model = self.ctx.model_by_rust(peel(base.ty).name)
        if model:
            info = next((f for f in model.fields.values() if f.py_name == node.attr), None)
            if info:
                attr_expr: ir.RExpr = ir.Attr(base=base, name=info.rust, ty=info.ty)
                if isinstance(node.value, ast.Name):
                    nn_attr = self.non_null_attrs.get((node.value.id, node.attr))
                    if nn_attr is not None and self.lookup(node.value.id) is nn_attr[0]:
                        return _unwrap_non_null(attr_expr, nn_attr[1])
                return attr_expr
            prop = model.methods.get(node.attr)
            if prop and prop.is_property:
                call = ir.method(base, prop.rust, ty=prop.sig.ret, mut_recv=prop.mutates_self)
                return self.question(call, prop.sig.ret, node) if prop.sig.fallible else call
            if node.attr in model.consts:
                cname, cty = model.consts[node.attr]
                return ir.Path(path=f"{model.rust}::{cname}", ty=cty, borrowed=(cty == STR))
        base_ty = peel(base.ty)
        if (tname := trait_name_of(base_ty)) is not None:
            tinfo = self.ctx.trait_by_rust(tname)
            if tinfo is not None:
                prop = tinfo.methods.get(node.attr)
                if prop and prop.is_property:
                    call = ir.method(base, prop.rust, ty=prop.sig.ret, mut_recv=prop.mutates_self)
                    return self.question(call, prop.sig.ret, node) if prop.sig.fallible else call
                if node.attr in tinfo.init_fields:
                    gname = f"py2rs_field_{tinfo.init_fields[node.attr].rust}"
                    return ir.method(base, gname, ty=tinfo.init_fields[node.attr].ty)
        if base_ty.name == "uuid::Uuid":
            if node.attr == "hex":
                return ir.method(ir.method(base, "simple"), "to_string", ty=STR)
            if node.attr == "urn":
                return ir.method(ir.method(base, "urn"), "to_string", ty=STR)
            if node.attr == "bytes":
                return ir.method(ir.method(base, "as_bytes"), "to_vec", ty=BYTES)
        if base_ty.name == "std::path::PathBuf":
            if node.attr == "name":
                return ir.Template(
                    template='{0}.file_name().and_then(|s| s.to_str()).unwrap_or("").to_string()',
                    args=[base],
                    ty=STR,
                )
            if node.attr == "stem":
                return ir.Template(
                    template='{0}.file_stem().and_then(|s| s.to_str()).unwrap_or("").to_string()',
                    args=[base],
                    ty=STR,
                )
            if node.attr == "suffix":
                return ir.Template(
                    template='{0}.extension().and_then(|s| s.to_str()).map(|s| format!(".{s}")).unwrap_or_default()',
                    args=[base],
                    ty=STR,
                )
            if node.attr == "parent":
                return ir.Template(
                    template="{0}.parent().map(|p| p.to_path_buf()).unwrap_or_else(|| {0}.clone())",
                    args=[base],
                    ty=T("std::path::PathBuf"),
                )
        if base_ty.name == "rt::ParsedUrl":
            if node.attr in ("scheme", "netloc", "path", "params", "query", "fragment"):
                return ir.Attr(base=base, name=node.attr, ty=STR)
            if node.attr == "hostname":
                return ir.method(base, "hostname", ty=T("Option", STR))
            if node.attr == "port":
                return ir.method(base, "port", ty=T("Option", INT))
        if base_ty.name in ("chrono::DateTime<chrono::Utc>", "chrono::NaiveDate"):
            if node.attr in ("year", "month", "day"):
                return ir.Cast(
                    operand=ir.Call(
                        func=ir.Path(path=f"chrono::Datelike::{node.attr}"),
                        args=[self.ref_of(base)],
                        ty=T("u32"),
                    ),
                    ty=INT,
                )
            if base_ty.name == "chrono::DateTime<chrono::Utc>" and node.attr in (
                "hour",
                "minute",
                "second",
            ):
                return ir.Cast(
                    operand=ir.Call(
                        func=ir.Path(path=f"chrono::Timelike::{node.attr}"),
                        args=[self.ref_of(base)],
                        ty=T("u32"),
                    ),
                    ty=INT,
                )
        if base_ty.name in ("reqwest::Response", "reqwest::blocking::Response"):
            if node.attr == "status_code":
                return ir.Cast(
                    operand=ir.method(ir.method(base, "status"), "as_u16", ty=T("u16")),
                    ty=INT,
                )
            if node.attr == "is_success":
                return ir.method(ir.method(base, "status"), "is_success", ty=BOOL)
            if node.attr == "is_error":
                return ir.Template(
                    template="({0}.status().is_client_error() || {0}.status().is_server_error())",
                    args=[base],
                    ty=BOOL,
                )
            if node.attr == "url":
                return ir.method(ir.method(base, "url"), "to_string", ty=STR)
        if base_ty.name == "polars::prelude::DataFrame":
            if node.attr == "shape":
                return ir.TupleX(
                    elems=[
                        ir.Cast(operand=ir.method(base, "height", ty=USIZE), ty=INT),
                        ir.Cast(operand=ir.method(ir.dup(base), "width", ty=USIZE), ty=INT),
                    ],
                    ty=T("tuple", INT, INT),
                )
            if node.attr == "columns":
                return ir.Template(
                    template="{0}.get_column_names().into_iter().map(|s| s.to_string()).collect::<Vec<String>>()",
                    args=[base],
                    ty=T("Vec", STR),
                )
        raise Unsupported("PY2RS029", f"attribute .{node.attr} of {base_ty.rust()}", node)

    def _project_value(self, name: str) -> ir.RExpr | None:
        """`m.CONST`, `m.Enum.MEMBER` through an imported project module."""
        member = self.ctx.project_member(name)
        if member is not None and member[0].kind == "const":
            sym, prefix = member
            rust = sym.obj.rust
            path = f"&*{prefix}::{rust[2:]}" if rust.startswith("&*") else f"{prefix}::{rust}"
            return ir.Path(path=path, ty=sym.obj.ty, borrowed=sym.obj.borrowed)
        head, _, attr = name.rpartition(".")
        enum_member = self.ctx.project_member(head) if "." in head else None
        if enum_member is not None and enum_member[0].kind == "enum":
            sym, prefix = enum_member
            if attr in sym.obj.members:
                path = f"{prefix}::{sym.obj.rust}::{sym.obj.members[attr]}"
                return ir.Path(path=path, ty=T(sym.obj.rust))
        return None

    # -- operators ------------------------------------------------------------------------
    def expr_UnaryOp(self, node: ast.UnaryOp) -> ir.RExpr:
        if isinstance(node.op, ast.Not):
            return not_(self.cond(node.operand))
        e = self.expr(node.operand)
        ty = peel(e.ty)
        if isinstance(node.op, ast.USub) and ty in (INT, FLOAT):
            if isinstance(e, ir.Lit) and isinstance(e.value, int | float):
                return ir.lit(e.kind, -e.value, ty)
            if ty == INT and self.ctx.cfg.int_overflow != "native":
                self.drift("PY2RS041", node, "i64 negation")
                if self.ctx.cfg.int_overflow == "wrapping":
                    return ir.method(e, "wrapping_neg", ty=INT)
                return ir.rt("neg", e, ty=INT)
            return ir.Un(op="-", operand=e, ty=ty)
        if isinstance(node.op, ast.UAdd) and ty in (INT, FLOAT):
            return e
        if isinstance(node.op, ast.Invert) and ty == INT:
            return ir.Un(op="!", operand=e, ty=INT)
        raise Unsupported("PY2RS038", f"unary operator on {ty.rust()}", node)

    def numeric(self, a: ir.RExpr, b: ir.RExpr) -> tuple[ir.RExpr, ir.RExpr, RType]:
        ta, tb = peel(a.ty), peel(b.ty)
        if FLOAT in (ta, tb) and {ta, tb} <= {INT, FLOAT}:
            return self.coerce(a, FLOAT, promote=True), self.coerce(b, FLOAT, promote=True), FLOAT
        return a, b, ta if ta == tb else UNKNOWN

    def expr_BinOp(self, node: ast.BinOp) -> ir.RExpr:
        a, b = self.expr(node.left), self.expr(node.right)
        op = type(node.op)
        if op is ast.BitOr and peel(a.ty).name == peel(b.ty).name == MAP:
            return self._merge_dict_items([(None, a), (None, b)], node)
        if peel(a.ty).name == peel(b.ty).name == SET and op in (
            ast.BitOr,
            ast.BitAnd,
            ast.Sub,
            ast.BitXor,
        ):
            set_method = {
                ast.BitOr: "union",
                ast.BitAnd: "intersection",
                ast.Sub: "difference",
                ast.BitXor: "symmetric_difference",
            }[op]
            it = ir.method(ir.method(a, set_method, self.ref_of(b)), "cloned")
            return ir.method(it, "collect", ty=peel(a.ty), turbofish=T(SET, UNKNOWN))
        if (
            op is ast.Div
            and peel(a.ty).name == "std::path::PathBuf"
            and peel(b.ty).name
            in (
                "String",
                "std::path::PathBuf",
            )
        ):
            return ir.method(a, "join", b, ty=T("std::path::PathBuf"))
        special = self._seq_op(node, op, a, b)
        if special:
            return special
        a, b, ty = self.numeric(a, b)
        if op in ARITH:
            if ty not in (INT, FLOAT) and not ty.unknown:
                raise Unsupported(
                    "PY2RS038", f"operator on {peel(a.ty).rust()} and {peel(b.ty).rust()}", node
                )
            if ty == INT:
                return self.int_op(ARITH[op], a, b, node)
            return bin_(ARITH[op], a, b, ty)
        if ty not in (INT, FLOAT):
            raise Unsupported("PY2RS036", "arithmetic on operands of unknown type", node)
        if op is ast.Div:
            fa, fb = self.coerce(a, FLOAT, promote=True), self.coerce(b, FLOAT, promote=True)
            if self.catches("ZeroDivisionError"):
                return self.question(ir.rt("try_div", fa, fb), FLOAT, node)
            if isinstance(fb, ir.Lit) and fb.value:  # a non-zero literal divisor cannot raise
                return bin_("/", fa, fb, FLOAT)
            self.drift("PY2RS046", node, "float division by zero panics")
            return ir.rt("div", fa, fb, ty=FLOAT)
        if op in (ast.FloorDiv, ast.Mod):
            return self._floor_op(op, a, b, ty, node)
        if op is ast.Pow:
            return self._pow(node, a, b, ty)
        if op in BITS and ty == INT:
            return bin_(BITS[op], a, b, INT)
        raise Unsupported("PY2RS038", f"operator {op.__name__}", node)

    def int_op(self, sym: str, a: ir.RExpr, b: ir.RExpr, node: ast.AST) -> ir.RExpr:
        """`a <sym> b` on i64 according to the overflow policy (checked panics, wrapping wraps)."""
        self.drift("PY2RS041", node, "i64 arithmetic")
        name = {"+": "add", "-": "sub", "*": "mul"}[sym]
        mode = self.ctx.cfg.int_overflow
        if mode == "native":
            return bin_(sym, a, b, INT)
        if mode == "wrapping":
            return ir.method(a, f"wrapping_{name}", b, ty=INT)
        return ir.rt(name, a, b, ty=INT)

    def _floor_op(self, op: type, a: ir.RExpr, b: ir.RExpr, ty: RType, node: ast.AST) -> ir.RExpr:
        floor = op is ast.FloorDiv
        if ty == FLOAT:
            name = "floordiv_f" if floor else "floormod_f"
            if self.catches("ZeroDivisionError"):
                return self.question(ir.rt(f"try_{name}", a, b), FLOAT, node)
            self.drift("PY2RS046", node, "float floor division/modulo by zero panics")
            return ir.rt(name, a, b, ty=FLOAT)
        if nonneg(a) and (ir.lit_int(b) or 0) > 0:
            return bin_("/" if floor else "%", a, b, INT)
        if self.catches("ZeroDivisionError"):
            return self.question(
                ir.rt("try_floordiv" if floor else "try_floormod", a, b), INT, node
            )
        return ir.rt("floordiv" if floor else "floormod", a, b, ty=INT)

    def _pow(self, node: ast.AST, a: ir.RExpr, b: ir.RExpr, ty: RType) -> ir.RExpr:
        if ty == FLOAT:
            return ir.method(a, "powf", b, ty=FLOAT)
        self.drift("PY2RS041", node, "i64 power")
        if not nonneg(b):
            raise Unsupported("PY2RS038", "integer ** with a possibly negative exponent", node)
        mode = self.ctx.cfg.int_overflow
        if mode == "checked":
            return ir.rt("pow", a, b, ty=INT)
        exp = b if ir.lit_int(b) is not None else ir.Cast(operand=b, ty=U32)
        return ir.method(a, "wrapping_pow" if mode == "wrapping" else "pow", exp, ty=INT)

    def _seq_op(self, node: ast.BinOp, op: type, a: ir.RExpr, b: ir.RExpr) -> ir.RExpr | None:
        ta, tb = peel(a.ty), peel(b.ty)
        if op is ast.Add and ta == STR and tb == STR:
            return _merge_format(a, b)
        if op is ast.Add and ta.name == "Vec" and ta == tb:
            both = ir.method(ir.method(a, "iter"), "chain", ir.method(b, "iter"))
            return ir.method(
                ir.method(both, "cloned"), "collect", ty=ta, turbofish=T("Vec", UNKNOWN)
            )
        if op is ast.Mult:
            if tb.name in ("String", "Vec") and ta == INT:
                a, b, ta, tb = b, a, tb, ta
            if tb == INT and ta == STR:
                return ir.method(a, "repeat", usize(b), ty=STR)
            if (
                not self.shared
                and tb == INT
                and ta.name == "Vec"
                and self._shares_mutable(ta, True)
            ):
                raise Unsupported(
                    "PY2RS040",
                    "list repetition shares one mutable element between all copies",
                    node,
                )
            if tb == INT and isinstance(node.left, ast.List) and len(node.left.elts) == 1:
                first = self.expr(node.left.elts[0])
                return ir.Macro(name="vec_repeat", args=[first, usize(b)], ty=T("Vec", first.ty))
            if tb == INT and ta.name == "Vec":
                rep = ir.Call(func=ir.Path(path="std::iter::repeat_n"), args=[a, usize(b)])
                return ir.method(
                    ir.method(rep, "flatten"), "collect", ty=ta, turbofish=T("Vec", UNKNOWN)
                )
        return None

    # -- boolean logic and comparisons ----------------------------------------------------
    def cond(self, node: ast.expr) -> ir.RExpr:
        """`node` as a Rust bool, applying Python truthiness to each operand."""
        if isinstance(node, ast.BoolOp):
            is_and = isinstance(node.op, ast.And)
            op = "&&" if is_and else "||"
            out = self.cond(node.values[0])
            before_v, before_a = self.non_null, self.non_null_attrs
            try:
                for prev, v in zip(node.values, node.values[1:], strict=False):
                    vars_nn, attrs_nn = self._test_narrowings(prev, positive=is_and)
                    if vars_nn:
                        self.non_null = {**self.non_null, **vars_nn}
                    if attrs_nn:
                        self.non_null_attrs = {**self.non_null_attrs, **attrs_nn}
                    out = bin_(op, out, self.cond(v), BOOL)
            finally:
                self.non_null = before_v
                self.non_null_attrs = before_a
            return out
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return not_(self.cond(node.operand))
        return self.truthy(self.expr(node), node)

    def expr_BoolOp(self, node: ast.BoolOp) -> ir.RExpr:
        vals = [self.expr(v) for v in node.values]
        if all(peel(v.ty) == BOOL for v in vals):
            return self.cond(node)
        out = vals[0]
        for v in vals[1:]:  # `a or b or c` is `(a or b) or c`: each step yields an operand
            out = self._logic(node, out, v, isinstance(node.op, ast.Or))
        return out

    def _logic(self, node: ast.BoolOp, a: ir.RExpr, b: ir.RExpr, is_or: bool) -> ir.RExpr:
        """`a or b` / `a and b` return one of the operands (never a bool), `b` only when needed."""
        ta, tb = peel(a.ty), peel(b.ty)
        if is_or and ta.name == "Option":
            inner = arg(ta)
            probe = ir.Var(name="v", ty=T("&", inner))
            keep = ir.Closure(params=[ir.PVar("v")], body=self.truthy(probe, node))
            owned = ir.CloneX(operand=a, ty=ta) if ir.is_place(a) else a  # filter() consumes
            filtered = ir.method(owned, "filter", keep, ty=ta)
            if tb.name == "Option":
                return ir.method(
                    filtered, "or_else", ir.Closure(params=[], body=b), ty=unify(ta, tb)
                )
            coerced = self.coerce(b, inner)
            if isinstance(coerced, ir.Lit) and (
                (coerced.kind == "str" and coerced.value == "")
                or (coerced.kind == "int" and coerced.value == 0)
                or (coerced.kind == "float" and coerced.value == 0.0)
                or (coerced.kind == "bool" and coerced.value is False)
            ):
                return ir.method(filtered, "unwrap_or_default", ty=inner)
            lazy = ir.Closure(params=[], body=coerced)
            return ir.method(filtered, "unwrap_or_else", lazy, ty=inner)
        ty = unify(ta, tb)
        if not ty.known:
            raise Unsupported("PY2RS036", "and/or on operands of unknown or mixed type", node)
        a, b = self.coerce(a, ty), self.coerce(b, ty)
        if ir.is_place(a):
            test = self.truthy(ir.dup(a), node)
            then, other = (a, b) if is_or else (b, ir.dup(a))
            return ir.IfX(cond=test, then=then, other=other, ty=ty)
        name = f"tmp_{node.lineno}_{node.col_offset}"  # evaluate a non-trivial left operand once
        held = ir.Var(name=name, ty=ty)
        then, other = (held, b) if is_or else (b, ir.dup(held))
        out = ir.IfX(cond=self.truthy(ir.dup(held), node), then=then, other=other, ty=ty)
        return ir.BlockX(stmts=[ir.Let(ir.PVar(name), ty, a)], tail=out, ty=ty)

    def expr_Compare(self, node: ast.Compare) -> ir.RExpr:
        operands = [node.left, *node.comparators]
        parts: list[ir.RExpr] = []
        for i, op in enumerate(node.ops):
            if i and not isinstance(operands[i], SIMPLE_NODES):
                raise Unsupported(
                    "PY2RS038", "chained comparison with a computed middle operand", node
                )
            parts.append(self._compare(node, op, operands[i], operands[i + 1]))
        out = parts[0]
        for p in parts[1:]:
            out = bin_("&&", out, p, BOOL)
        return out

    def _compare(
        self, node: ast.AST, op: ast.cmpop, a_node: ast.expr, b_node: ast.expr
    ) -> ir.RExpr:
        if isinstance(op, (ast.In, ast.NotIn)):
            found = self._contains(self.expr(a_node), b_node, node)
            return not_(found) if isinstance(op, ast.NotIn) else found
        a, b = self.expr(a_node), self.expr(b_node)
        nones = [x for x in (a, b) if is_none(x)]
        if nones and isinstance(op, (ast.Is, ast.IsNot, ast.Eq, ast.NotEq)):
            other = b if a is nones[0] else a
            return self._none_test(node, other, isinstance(op, (ast.IsNot, ast.NotEq)))
        sym = CMP.get(type(op))
        if sym is None:
            raise Unsupported("PY2RS038", f"comparison {type(op).__name__}", node)
        if sym in ("<", "<=", ">", ">=") and (peel(a.ty) == VALUE or peel(b.ty) == VALUE):
            raise Unsupported("PY2RS038", f"ordering comparison ({sym}) on serde_json::Value", node)
        if peel(a.ty).unknown or peel(b.ty).unknown:
            raise Unsupported("PY2RS038", f"comparison ({sym}) on operand of unknown type", node)
        return self._cmp(a, sym, b)

    def _pair(self, a: ir.RExpr, b: ir.RExpr) -> tuple[ir.RExpr, ir.RExpr]:
        """Bring two compared operands to a common Rust type (Some(..), Literal variant, int -> f64)."""
        ta, tb = peel(a.ty), peel(b.ty)
        lit_enums = self.ctx.lit_enums
        if ta.name == "Option" and tb.name != "Option":
            return a, self.coerce(b, ta)
        if (tb.name == "Option" and ta.name != "Option") or tb.name in lit_enums:
            return self.coerce(a, tb), b
        if ta.name in lit_enums:
            return a, self.coerce(b, ta)
        if ta == STR and tb == STR:
            return self.as_str(a), self.as_str(b)
        a, b, _ = self.numeric(a, b)
        return a, b

    def _none_test(self, node: ast.AST, value: ir.RExpr, negate: bool) -> ir.RExpr:
        """`x is None` for Option, JSON values (null) and nested Option<Value>."""
        ty = peel(value.ty)
        if ty == VALUE:
            test = ir.method(value, "is_null", ty=BOOL)
            return not_(test) if negate else test
        if ty.name == "Option" and arg(ty) == VALUE:
            is_value = ir.method(ir.Var(name="v", ty=T("&", VALUE)), "is_null", ty=BOOL)
            closure = ir.Closure(params=[ir.PVar("v")], body=not_(is_value))
            some = ir.method(ir.method(value, "as_ref"), "is_some_and", closure, ty=BOOL)
            return some if negate else not_(some)
        if ty.name == "Option":
            return ir.method(value, "is_some" if negate else "is_none", ty=BOOL)
        if not ty.known or ty.name.startswith("Py2rsUnmapped") or is_none(value):
            raise Unsupported("PY2RS036", "`is None` on a value of unknown type", node)
        return ir.lit("bool", negate, BOOL)  # a typed non-Optional value is never None

    def _cmp(self, a: ir.RExpr, sym: str, b: ir.RExpr) -> ir.RExpr:
        a, b = self._pair(a, b)
        return bin_(sym, cmp_operand(a), cmp_operand(b), BOOL)

    def _contains(self, item: ir.RExpr, box: ast.expr, node: ast.AST) -> ir.RExpr:
        ti = peel(item.ty)
        consts = (
            isinstance(box, (ast.Tuple, ast.List, ast.Set))
            and box.elts
            and all(
                isinstance(e, ast.Constant)
                and isinstance(e.value, (str, int))
                and not isinstance(e.value, bool)
                for e in box.elts
            )
        )
        if consts and ti in (STR, INT):
            pats: list[ir.Pat] = [ir.PExpr(self.expr(e)) for e in box.elts]
            subject = self.as_str(item) if ti == STR else item
            return ir.Macro(name="matches", args=[subject], pat=ir.POr(pats), ty=BOOL)
        c = self.expr(box)
        name = peel(c.ty).name
        if name == MAP:
            return ir.method(c, "contains_key", self.ref_of(item), ty=BOOL)
        if name in (SET, "String") and (name == SET or ti == STR):
            return ir.method(c, "contains", self.ref_of(item), ty=BOOL)
        if name == "Vec":
            test = ir.Closure(
                params=[ir.PVar("e")],
                body=bin_(
                    "==",
                    ir.Deref(operand=ir.Var(name="e", ty=T("&", ti)), ty=ti),
                    cmp_operand(item),
                    BOOL,
                ),
            )
            return ir.method(ir.method(c, "iter"), "any", test, ty=BOOL)
        raise Unsupported("PY2RS038", f"`in` on {peel(c.ty).rust()}", node)

    def _narrow_target(
        self, node: ast.expr
    ) -> tuple[str | None, Var | None, tuple[str, str] | None, tuple[Var, RType] | None]:
        """Resolve a local `x` or model attribute `obj.attr` whose type is a narrowable Option."""
        if isinstance(node, ast.Name):
            var = self.lookup(node.id)
            if var is not None and var.ty.name == "Option" and arg(var.ty) in NARROWABLE_INNERS:
                return node.id, var, None, None
            return None, None, None, None
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            obj_var = self.lookup(node.value.id)
            if obj_var is None:
                return None, None, None, None
            model = self.ctx.model_by_rust(peel(obj_var.ty).name)
            if model is None:
                return None, None, None, None
            info = next((f for f in model.fields.values() if f.py_name == node.attr), None)
            if info is not None and info.ty.name == "Option" and arg(info.ty) in NARROWABLE_INNERS:
                return None, None, (node.value.id, node.attr), (obj_var, info.ty)
        return None, None, None, None

    def _test_narrowings(
        self, test: ast.expr, *, positive: bool
    ) -> tuple[dict[str, Var], dict[tuple[str, str], tuple[Var, RType]]]:
        """Extract local/attribute Options proven non-None when `test` is True (`positive`) or False."""
        vars_nn: dict[str, Var] = {}
        attrs_nn: dict[tuple[str, str], tuple[Var, RType]] = {}

        def record(target: ast.expr) -> None:
            name, var, akey, aval = self._narrow_target(target)
            if name is not None and var is not None:
                vars_nn[name] = var
            elif akey is not None and aval is not None:
                attrs_nn[akey] = aval

        def visit(node: ast.expr, pos: bool) -> None:
            if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
                visit(node.operand, not pos)
                return
            if isinstance(node, ast.BoolOp):
                if pos and isinstance(node.op, ast.And):
                    for v in node.values:
                        visit(v, True)
                elif not pos and isinstance(node.op, ast.Or):
                    for v in node.values:
                        visit(v, False)
                return
            if isinstance(node, ast.Compare) and len(node.ops) == 1:
                op = node.ops[0]
                want_op = ast.IsNot if pos else ast.Is
                if isinstance(op, want_op):
                    left, right = node.left, node.comparators[0]
                    if isinstance(right, ast.Constant) and right.value is None:
                        record(left)
                    elif isinstance(left, ast.Constant) and left.value is None:
                        record(right)
                return
            if pos and isinstance(node, (ast.Name, ast.Attribute)):
                record(node)

        visit(test, positive)
        return vars_nn, attrs_nn

    def _is_same_target(
        self,
        branch: ast.expr,
        vars_nn: dict[str, Var],
        attrs_nn: dict[tuple[str, str], tuple[Var, RType]],
    ) -> bool:
        if isinstance(branch, ast.Name) and branch.id in vars_nn:
            return True
        return (
            isinstance(branch, ast.Attribute)
            and isinstance(branch.value, ast.Name)
            and (branch.value.id, branch.attr) in attrs_nn
        )

    def _expr_with_narrowing(
        self, branch: ast.expr, test: ast.expr, *, positive: bool, skip_bare: bool = False
    ) -> ir.RExpr:
        vars_nn, attrs_nn = self._test_narrowings(test, positive=positive)
        if not vars_nn and not attrs_nn:
            return self.expr(branch)
        if skip_bare and self._is_same_target(branch, vars_nn, attrs_nn):
            return self.expr(branch)
        if any(
            isinstance(n, (ast.Lambda, ast.GeneratorExp, ast.NamedExpr)) for n in ast.walk(branch)
        ):
            return self.expr(branch)
        before_v, before_a = self.non_null, self.non_null_attrs
        self.non_null = {**before_v, **vars_nn}
        self.non_null_attrs = {**before_a, **attrs_nn}
        try:
            return self.expr(branch)
        finally:
            self.non_null = before_v
            self.non_null_attrs = before_a

    def expr_IfExp(self, node: ast.IfExp) -> ir.RExpr:
        test = self.cond(node.test)
        b_probe = self._expr_with_narrowing(node.orelse, node.test, positive=False)
        a = self._expr_with_narrowing(
            node.body, node.test, positive=True, skip_bare=peel(b_probe.ty).name == "Option"
        )
        b = (
            self._expr_with_narrowing(node.orelse, node.test, positive=False, skip_bare=True)
            if peel(a.ty).name == "Option"
            else b_probe
        )
        ty = unify(peel(a.ty), peel(b.ty))
        return ir.IfX(cond=test, then=self.coerce(a, ty), other=self.coerce(b, ty), ty=ty)

    def _common_traits(self, items: list[ir.RExpr]) -> list[str]:
        """Trait names (Python names) shared by every element of a heterogeneous literal."""
        sets: list[set[str]] = []
        for it in items:
            t = peel(it.ty)
            if (tr := trait_name_of(t)) is not None:
                py_t = next((k for k, v in self.ctx.traits.items() if v.rust == tr), None)
                if py_t is None:
                    return []
                sets.append({py_t})
            elif (m := self.ctx.model_by_rust(t.name)) is not None and m.traits:
                sets.append(set(m.traits))
            else:
                return []
        if not sets:
            return []
        common = set.intersection(*sets)
        # Preserve declaration order from the first element's traits when possible.
        first = peel(items[0].ty)
        m0 = self.ctx.model_by_rust(first.name)
        order = m0.traits if m0 is not None else sorted(common)
        return [t for t in order if t in common]

    # -- containers, subscripts -----------------------------------------------------------
    def _elements(self, nodes: list[ast.expr]) -> tuple[list[ir.RExpr], RType]:
        items = []
        for n in nodes:
            if isinstance(n, ast.Starred):
                raise Unsupported("PY2RS034", "starred expression in a literal", n)
            items.append(self.expr(n))
        ty = UNKNOWN
        for it in items:
            found = peel(it.ty)
            if not (compatible(ty, found) or compatible(found, ty)):
                common = self._common_traits(items)
                if len(common) == 1:
                    tr_ty = self.ctx.trait_obj_ty(self.ctx.traits[common[0]].rust)
                    return [self.coerce(i, tr_ty) for i in items], tr_ty
                if len(common) > 1:
                    return items, UNKNOWN
                # a heterogeneous literal: JSON values, which keep each element's own type
                self.ctx.col.diag(
                    "PY2RS007", nodes[0], "mixed-type literal becomes JSON values", severity="info"
                )
                return [self.coerce(i, VALUE) for i in items], VALUE
            ty = unify(ty, found)
        return [self.coerce(i, ty) for i in items], ty

    def expr_List(self, node: ast.List) -> ir.RExpr:
        items, ty = self._elements(node.elts)
        if not items:
            return ir.Call(func=ir.Path(path="Vec::new"), ty=T("Vec", UNKNOWN))
        return ir.Macro(name="vec", args=items, ty=T("Vec", ty))

    def expr_Tuple(self, node: ast.Tuple) -> ir.RExpr:
        items = [self.expr(n) for n in node.elts]
        return ir.TupleX(
            elems=items, ty=T("tuple", *(peel(i.ty) for i in items)) if items else UNIT
        )

    def expr_Set(self, node: ast.Set) -> ir.RExpr:
        items, ty = self._elements(node.elts)
        arr = ir.ArrayX(elems=items, ty=T("Array", ty))
        return ir.Call(func=ir.Path(path=f"{SET}::from"), args=[arr], ty=T(SET, ty))

    def expr_Dict(self, node: ast.Dict) -> ir.RExpr:
        if any(k is None for k in node.keys):
            return self._dict_unpack(node)
        keys, kt = self._elements([k for k in node.keys if k is not None])
        vals, vt = self._elements(node.values)
        if not keys:
            return ir.Call(func=ir.Path(path=f"{MAP}::new"), ty=T(MAP, UNKNOWN, UNKNOWN))
        pairs = ir.ArrayX(
            elems=[ir.TupleX(elems=[k, v]) for k, v in zip(keys, vals, strict=False)],
            ty=T("Array", UNKNOWN),
        )
        return ir.Call(func=ir.Path(path=f"{MAP}::from"), args=[pairs], ty=T(MAP, kt, vt))

    def _dict_unpack(self, node: ast.Dict) -> ir.RExpr:
        items = [
            (key, value)
            for key, value in zip(node.keys, node.values, strict=True)
            if key is not None or not (isinstance(value, ast.Dict) and not value.keys)
        ]
        if all(key is not None for key, _ in items):
            literal = ast.Dict(keys=[key for key, _ in items], values=[value for _, value in items])
            return self.expr_Dict(ast.copy_location(literal, node))
        entries = [
            (self.expr(key) if key is not None else None, self.expr(value)) for key, value in items
        ]
        return self._merge_dict_items(entries, node)

    def _merge_dict_items(
        self, entries: list[tuple[ir.RExpr | None, ir.RExpr]], node: ast.expr
    ) -> ir.RExpr:
        mappings = [peel(value.ty) for key, value in entries if key is None]
        ty = mappings[0]
        if (
            ty.name != MAP
            or not ty.known
            or arg(ty) not in (STR, INT, BOOL)
            or any(other != ty for other in mappings)
        ):
            raise Unsupported(
                "PY2RS034", "dict merge needs one known map type with scalar keys", node
            )

        def staged(expr: ir.RExpr, stored: RType) -> ir.RExpr:
            if not any(isinstance(part, ir.Borrow) for part in ir.walk(expr)):
                return expr
            # Drop temporary guards before evaluating the next Python operand.
            return ir.BlockX(
                stmts=[ir.Let(ir.PVar("item"), stored, expr)],
                tail=ir.Var(name="item", ty=stored),
                ty=stored,
            )

        if len(entries) == 1:
            return staged(ir.CloneX(operand=entries[0][1], ty=ty), ty)
        key_ty, value_ty = ty.args
        iterator_ty = T("Iter", T("tuple", key_ty, value_ty))
        sources: list[ir.RExpr] = []
        for key, value in entries:
            if key is None:
                snapshot = ir.CloneX(operand=value, ty=ty)
                sources.append(ir.method(staged(snapshot, ty), "into_iter", ty=iterator_ty))
                continue
            if key_ty != peel(key.ty) or (
                value_ty != VALUE and not compatible(value_ty, peel(value.ty))
            ):
                raise Unsupported(
                    "PY2RS034", "dict item does not match the unpacked map type", node
                )
            pair = ir.TupleX(
                elems=[
                    staged(self.coerce(key, key_ty), key_ty),
                    staged(self.coerce(value, value_ty), value_ty),
                ],
                ty=T("tuple", key_ty, value_ty),
            )
            sources.append(
                ir.Call(func=ir.Path(path="std::iter::once"), args=[pair], ty=iterator_ty)
            )
        ordered = sources[0]
        for source in sources[1:]:
            ordered = ir.method(ordered, "chain", source, ty=iterator_ty)
        return ir.method(ordered, "collect", ty=ty, turbofish=ty)

    def expr_Subscript(self, node: ast.Subscript) -> ir.RExpr:
        base = self.expr(node.value)
        if isinstance(node.slice, ast.Slice):
            return self._slice(node, base, node.slice)
        index = self.expr(node.slice)
        tb, ti = peel(base.ty), peel(index.ty)
        model = self.ctx.model_by_rust(tb.name)
        if (
            model is not None
            and model.source == "typeddict"
            and isinstance(node.ctx, ast.Load)
            and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, str)
        ):
            field = model.fields.get(node.slice.value)
            if field is not None and field.default is None and field.ty.known:
                return ir.Attr(base=base, name=field.rust, ty=field.ty)
            raise Unsupported("PY2RS019", "indexing a TypedDict key that may be absent", node)
        if tb.name == MAP and self.catches("KeyError"):
            found = ir.method(ir.method(base, "get", self.ref_of(index)), "cloned")
            absent = ir.Closure(params=[], body=ir.rt("key_error", ir.Ref(operand=ir.dup(index))))
            return self.question(ir.method(found, "ok_or_else", absent), arg(tb, 1), node)
        if tb.name == "serde_json::Value" and ti in (STR, INT):
            fn, key = ("value_item", self.as_str(index)) if ti == STR else ("value_at", index)
            call = ir.rt(fn, self.ref_of(base), key, ty=VALUE)
            if self.catches("KeyError" if ti == STR else "IndexError"):
                return self.question(call, VALUE, node)
            self.drift(
                "PY2RS045", node, "indexing JSON data panics instead of raising KeyError/IndexError"
            )
            return ir.rt("or_panic", call, ty=VALUE)
        if tb.name == MAP:
            return ir.Index(base=base, index=self.ref_of(index), ty=arg(tb, 1))
        if ti != INT and not ti.unknown:
            raise Unsupported("PY2RS038", f"subscript with a {ti.rust()} index", node)
        if self.catches("IndexError"):
            if tb.name == "Vec":
                checked = ir.rt("try_idx", index, ir.method(ir.dup(base), "len", ty=USIZE))
                return ir.Index(base=base, index=self.question(checked, USIZE, node), ty=arg(tb))
            if tb == STR:
                checked = ir.rt("try_str_item", self.ref_of(base), index, ty=STR)
                return self.question(checked, STR, node)
        self.drift("PY2RS045", node, "indexing panics instead of raising IndexError/KeyError")
        if tb.name == "Vec":
            lit = ir.lit_int(index)
            direct = lit is not None and lit >= 0
            pos = (
                index
                if direct
                else ir.rt("idx", index, ir.method(ir.dup(base), "len", ty=USIZE), ty=USIZE)
            )
            return ir.Index(base=base, index=pos, ty=arg(tb))
        if tb.name == "String":
            return ir.rt("str_index", self.ref_of(base), index, ty=STR)
        pos_lit = ir.lit_int(index)
        if tb.name == "tuple" and pos_lit is not None and 0 <= pos_lit < len(tb.args):
            return ir.Attr(base=base, name=str(pos_lit), ty=tb.args[pos_lit])
        raise Unsupported("PY2RS019", f"subscript on a value of type {tb.rust()}", node)

    def _slice(self, node: ast.Subscript, base: ir.RExpr, sl: ast.Slice) -> ir.RExpr:
        tb = peel(base.ty)
        if tb.name not in ("String", "Vec"):
            raise Unsupported("PY2RS023", f"slice of {tb.rust()}", node)
        step = self.expr(sl.step) if sl.step else None
        if step is not None and not (isinstance(step, ir.Lit) and step.value == 1):
            if isinstance(step, ir.Lit) and step.value == -1 and not sl.lower and not sl.upper:
                if tb == STR:
                    chars = ir.method(ir.method(base, "chars"), "rev")
                    return ir.method(chars, "collect", ty=STR, turbofish=STR)
                rev = ir.method(ir.method(ir.method(base, "iter"), "rev"), "cloned")
                return ir.method(rev, "collect", ty=tb, turbofish=T("Vec", UNKNOWN))
            raise Unsupported("PY2RS023", "slice step other than 1 or a full reverse", node)

        def bound(part: ast.expr | None) -> ir.RExpr:
            if part is None:
                return ir.Lit(kind="none", ty=T("Option", INT))
            value = self.expr(part)
            if isinstance(value, ir.Call) and isinstance(value.func, ir.Path):
                op = value.func.path.removeprefix("rt::")
                if value.func.path.startswith("rt::") and op in ("add", "sub", "mul", "neg"):
                    # Values beyond i64 clamp to the same slice endpoint as the saturated value.
                    operand, *args = value.args
                    value = ir.method(operand, f"saturating_{op}", *args, ty=INT)
            return ir.Call(func=ir.Path(path="Some"), args=[value], ty=T("Option", INT))

        fn = "str_slice" if tb == STR else "list_slice"
        return ir.rt(fn, self.ref_of(base), bound(sl.lower), bound(sl.upper), ty=tb)

    # -- strings, lambdas, comprehensions -------------------------------------------------
    def expr_JoinedStr(self, node: ast.JoinedStr) -> ir.RExpr:
        return fstrings.joined(self, node)

    def expr_Lambda(self, node: ast.Lambda, param_types: list[RType] | None = None) -> ir.RExpr:
        a = node.args
        if a.vararg or a.kwarg or a.kwonlyargs or a.defaults:
            raise Unsupported("PY2RS015", "lambda with defaults or variadic parameters", node)
        if (
            param_types is None
        ):  # a stored or returned closure: Python reads names when it is called
            own = {p.arg for p in a.posonlyargs + a.args}
            late = {
                n.id
                for n in ast.walk(node.body)
                if isinstance(n, ast.Name)
                and n.id not in own
                and (n.id in self.late_bound or any(n.id in c for c in self.comp_vars))
            }
            if late:
                raise Unsupported(
                    "PY2RS026",
                    f"closure reads {sorted(late)[0]}, which changes after the closure is made",
                    node,
                )
        self.push()
        try:
            params: list[ir.Pat] = []
            for i, p in enumerate(a.posonlyargs + a.args):
                ty = param_types[i] if param_types and i < len(param_types) else UNKNOWN
                params.append(ir.PVar(self.declare(p.arg, ty).rust))
            self.closure_depth += 1
            try:
                body = self.expr(node.body)
            finally:
                self.closure_depth -= 1
        finally:
            self.pop()
        closure = ir.Closure(
            params=params, body=body, ty=T("Fn", peel(body.ty)), move=param_types is None
        )
        if param_types is not None:
            return closure
        # an escaping closure owns what it captures: a clone of each handle or value, so the
        # function can keep using its own (the closure shares the Python object)
        own = {p.arg for p in a.posonlyargs + a.args}
        caught: list[ir.RStmt] = []
        for name in dict.fromkeys(
            n.id for n in ast.walk(node.body) if isinstance(n, ast.Name) and n.id not in own
        ):
            var = self.lookup(name)
            if var is not None and not is_copy(peel(var.ty)) and var.ty.name not in ("Fn", "?"):
                clone = ir.CloneX(operand=ir.Var(name=var.rust, ty=var.ty), ty=var.ty)
                caught.append(ir.Let(ir.PVar(var.rust), None, clone))
        if not caught:
            return closure
        return ir.BlockX(stmts=caught, tail=closure, ty=closure.ty)

    def bind_target(self, target: ast.expr, ty: RType, allow_mut: bool = False) -> ir.Pat:
        """Declare the names bound by a for/comprehension target; return the Rust pattern."""
        if isinstance(target, ast.Name):
            if target.id == "_":
                return ir.PWild()
            return ir.PVar(
                self.declare(target.id, ty).rust,
                allow_mut and target.id in self.mutated and ty.name != "&mut",
            )
        if isinstance(target, ast.Tuple) and not any(
            isinstance(e, ast.Starred) for e in target.elts
        ):
            kids = [
                ty.args[i] if ty.name == "tuple" and i < len(ty.args) else UNKNOWN
                for i in range(len(target.elts))
            ]
            return ir.PTuple(
                [self.bind_target(e, k, allow_mut) for e, k in zip(target.elts, kids, strict=False)]
            )
        raise Unsupported("PY2RS035", "unsupported loop target", target)

    def _may_raise(self, node: ast.AST) -> bool:
        """Can evaluating `node` raise an error that a try could catch (index, key, division,
        int()/float(), a fallible function, a raising library call)?"""
        for n in ast.walk(node):
            if isinstance(n, ast.Subscript) and isinstance(n.ctx, ast.Load):
                if not isinstance(n.slice, ast.Slice):
                    return True
            elif isinstance(n, ast.BinOp) and isinstance(n.op, ast.FloorDiv | ast.Mod | ast.Div):
                if not (isinstance(n.right, ast.Constant) and n.right.value):
                    return True
            elif isinstance(n, ast.Call):
                f = n.func
                if isinstance(f, ast.Name):
                    sig = self.ctx.sigs.get(f.id)
                    if (
                        f.id in ("int", "float")
                        and n.args
                        and not isinstance(n.args[0], ast.Constant)
                    ):
                        return True
                    if sig is not None and sig.fallible:
                        return True
                entry = self.ctx.library_entry(dotted(f))
                if entry and entry.get("raises"):
                    return True
        return False

    def _comp(
        self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp, kind: str
    ) -> ir.RExpr:
        if any(g.is_async for g in node.generators):
            raise Unsupported("PY2RS011", "async comprehension", node)
        self.push()
        self.comp_vars.append(
            {n.id for g in node.generators for n in ast.walk(g.target) if isinstance(n, ast.Name)}
        )
        try:
            if (self.catch_stack or self.fallible) and self._may_raise(node):
                # `?` and labelled breaks cannot leave a closure: loops carry the error out
                if kind == "gen":
                    self.drift("PY2RS059", node, "generator evaluated eagerly")
                return self._comp_loops(node, "list" if kind == "gen" else kind)
            if len(node.generators) == 1:
                return self._comp_chain(node, kind)
            return self._comp_loops(node, kind)
        finally:
            self.comp_vars.pop()
            self.pop()

    def _comp_elt(
        self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp
    ) -> tuple[ir.RExpr, RType]:
        if isinstance(node, ast.DictComp):
            k, v = self.expr(node.key), self.expr(node.value)
            ty = T("tuple", peel(k.ty), peel(v.ty))
            return ir.TupleX(elems=[k, v], ty=ty), ty
        assert not isinstance(node, ast.DictComp)
        e = self.expr(node.elt)
        return e, peel(e.ty)

    def _comp_type(self, kind: str, ety: RType) -> RType:
        if kind == "set":
            return T(SET, ety)
        if kind == "dict":
            return T(MAP, arg(ety, 0), arg(ety, 1))
        return T("Vec", ety)

    def _comp_chain(
        self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp, kind: str
    ) -> ir.RExpr:
        gen = node.generators[0]
        it = self.as_iter(self.expr(gen.iter), gen.iter)
        item_ty = arg(it.ty)
        identity_filter = (
            bool(gen.ifs)
            and not isinstance(node, ast.DictComp)
            and isinstance(gen.target, ast.Name)
            and gen.target.id != "_"
            and isinstance(node.elt, ast.Name)
            and node.elt.id == gen.target.id
        )
        if identity_filter:
            bind_ty = item_ty if is_copy(item_ty) else T("&", item_ty)
            pat = self.bind_target(gen.target, bind_ty)
            self.closure_depth += 1
            try:
                conds = [self.cond(c) for c in gen.ifs]
            finally:
                self.closure_depth -= 1
            test = conds[0]
            for c in conds[1:]:
                test = bin_("&&", test, c, BOOL)
            defer_cloned = (
                isinstance(it, ir.Method)
                and it.name == "cloned"
                and not it.args
                and not is_copy(item_ty)
            )
            base_it = it.recv if defer_cloned else it
            fpat: ir.Pat = (
                ir.PExpr(ir.Ref(operand=ir.Var(name=pat.name, ty=bind_ty)))
                if isinstance(pat, ir.PVar) and (is_copy(item_ty) or defer_cloned)
                else pat
            )
            chain = ir.method(
                base_it, "filter", ir.Closure(params=[fpat], body=test), ty=T("Iter", item_ty)
            )
            if defer_cloned:
                chain = ir.method(chain, "cloned", ty=T("Iter", item_ty))
            if kind == "gen":
                return chain
            ty = self._comp_type(kind, item_ty)
            return ir.method(chain, "collect", ty=ty, turbofish=ty)
        pat = self.bind_target(gen.target, item_ty)
        self.closure_depth += 1  # the filter/map bodies below are closures
        try:
            conds = [self.cond(c) for c in gen.ifs]
            elt, ety = self._comp_elt(node)
        finally:
            self.closure_depth -= 1
        if conds:
            test = conds[0]
            for c in conds[1:]:
                test = bin_("&&", test, c, BOOL)
            some = ir.Call(func=ir.Path(path="Some"), args=[elt], ty=T("Option", ety))
            body = ir.IfX(
                cond=test,
                then=some,
                other=ir.Lit(kind="none", ty=T("Option", ety)),
                ty=T("Option", ety),
            )
            chain = ir.method(
                it, "filter_map", ir.Closure(params=[pat], body=body), ty=T("Iter", ety)
            )
        else:
            chain = ir.method(it, "map", ir.Closure(params=[pat], body=elt), ty=T("Iter", ety))
        if kind == "gen":
            return chain
        ty = self._comp_type(kind, ety)
        return ir.method(chain, "collect", ty=ty, turbofish=ty)

    def _comp_loops(
        self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp, kind: str
    ) -> ir.RExpr:
        """Several `for` clauses: nested loops filling a collection inside a block expression."""
        spans: list[tuple[ir.Pat, ir.RExpr, list[ir.RExpr]]] = []
        for gen in node.generators:
            it = self.as_iter(self.expr(gen.iter), gen.iter)
            pat = self.bind_target(gen.target, arg(it.ty))
            spans.append((pat, it, [self.cond(c) for c in gen.ifs]))
        elt, ety = self._comp_elt(node)
        ty = self._comp_type(kind, ety)
        out = ir.Var(name="out", ty=ty)
        if kind == "set":
            add = ir.method(out, "insert", elt)
        elif kind == "dict":
            add = ir.method(
                out,
                "insert",
                ir.Attr(base=ir.dup(elt), name="0"),
                ir.Attr(base=ir.dup(elt), name="1"),
            )
        else:
            add = ir.method(out, "push", elt)
        inner: list[ir.RStmt] = [ir.ExprS(add)]
        for pat, it, conds in reversed(spans):
            for c in reversed(conds):
                inner = [ir.IfS(c, inner)]
            inner = [ir.ForS(pat, it, inner)]
        new = ir.Call(func=ir.Path(path=f"{ty.name}::new"), ty=ty)
        stmts: list[ir.RStmt] = [ir.Let(ir.PVar("out", True), ty, new), *inner]
        tail: ir.RExpr = (
            ir.method(ir.Var(name="out", ty=ty), "into_iter", ty=T("Iter", ety))
            if kind == "gen"
            else ir.Var(name="out", ty=ty)
        )
        return ir.BlockX(stmts=stmts, tail=tail, ty=T("Iter", ety) if kind == "gen" else ty)

    def expr_ListComp(self, node: ast.ListComp) -> ir.RExpr:
        return self._comp(node, "list")

    def expr_SetComp(self, node: ast.SetComp) -> ir.RExpr:
        return self._comp(node, "set")

    def expr_DictComp(self, node: ast.DictComp) -> ir.RExpr:
        return self._comp(node, "dict")

    def expr_GeneratorExp(self, node: ast.GeneratorExp) -> ir.RExpr:
        return self._comp(node, "gen")

    def expr_NamedExpr(self, node: ast.NamedExpr) -> ir.RExpr:
        raise Unsupported(
            "PY2RS021", "walrus (:=) inside an expression that cannot be hoisted", node
        )

    def expr_Await(self, node: ast.Await) -> ir.RExpr:
        """`await f(x)` -> `f(x).await`; a fallible async function adds the `?` after it."""
        operand = self.expr(node.value)
        fut = peel(operand.ty)
        if fut.name == "tokio::task::JoinHandle":
            inner = arg(fut) if fut.args else UNIT
            self.ctx.templates += 1
            if inner.name == "Result" and len(inner.args) == 2:
                val_ty = inner.args[0]
                tpl = "{0}.await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string())).and_then(|r| r)"
                res = ir.Template(template=tpl, args=[operand], ty=val_ty)
                return self.question(res, val_ty, node)
            tpl = (
                "{0}.await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))"
            )
            res = ir.Template(template=tpl, args=[operand], ty=inner)
            if self.catches("RuntimeError"):
                return self.question(res, inner, node)
            self.drift("PY2RS045", node, "awaiting a task panics on JoinError outside a try")
            return ir.rt("or_panic", res, ty=inner)
        if fut.name != "Future":
            raise Unsupported("PY2RS011", "await of a value that is not a known coroutine", node)
        awaited = ir.AwaitX(operand=operand, ty=arg(fut), span=operand.span)
        if len(fut.args) > 1:  # Future<T, PyError>: the coroutine can raise
            return self.question(awaited, arg(fut), node)
        return awaited

    def expr_Yield(self, node: ast.Yield) -> ir.RExpr:
        raise Unsupported("PY2RS027", "yield", node)

    expr_YieldFrom = expr_Yield
