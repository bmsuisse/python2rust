"""f-strings and str() -> format!, following Python's formatting rules for common specs."""

from __future__ import annotations

import ast
import re

from ..ir import nodes as ir
from ..ir.rtypes import BOOL, FLOAT, INT, STR, peel
from .lowerer import Lowerer, Unsupported

SPEC = re.compile(r"^(?:(.)?([<>^]))?([+-])?(0)?(\d+)?(,)?(?:\.(\d+))?([dfFsxXbo])?$")


def display(lw: Lowerer, e: ir.RExpr, node: ast.AST | None) -> ir.RExpr:
    """An expression that yields `str(e)` as a format! argument."""
    ty = peel(e.ty)
    if ty.name == "uuid::Uuid":
        return e
    if ty.name == "std::path::PathBuf":
        return ir.method(ir.method(e, "to_string_lossy"), "into_owned", ty=STR)
    if ty.name == "chrono::DateTime<chrono::Utc>":
        return ir.method(e, "to_rfc3339", ty=STR)
    if ty.name == "chrono::NaiveDate":
        return e
    if ty.name == "rt::PyError":
        return ir.Attr(base=e, name="message", ty=STR)
    if ty in (STR, INT):
        return e
    if ty == FLOAT:
        lw.ctx.col.drift("PY2RS042", node, "str(float)")
        return ir.rt("fmt_float", e, ty=STR)
    if ty == BOOL:
        return ir.rt("fmt_bool", e, ty=STR)
    model = lw.ctx.model_by_rust(ty.name)
    if model is not None and "__str__" in model.methods:
        m = model.methods["__str__"]
        call = ir.method(e, m.rust, ty=STR, mut_recv=m.mutates_self)
        if m.sig.fallible and node is not None:
            return lw.question(call, STR, node)
        return call
    raise Unsupported("PY2RS022", f"str() of a value of type {ty.rust()}", node)


def _rust_spec(lw: Lowerer, spec: str, e: ir.RExpr, node: ast.AST | None) -> tuple[str, ir.RExpr]:
    m = SPEC.match(spec)
    ty = peel(e.ty)
    if not m or m[1] in ("{", "}"):
        raise Unsupported("PY2RS022", f"format spec {spec!r}", node)
    fill, align, sign, zero, width, comma, prec, kind = m.groups()
    if comma:
        if ty not in (INT, FLOAT) or sign or zero or kind not in (None, "d", "f", "F"):
            raise Unsupported("PY2RS022", f"format spec {spec!r}", node)
        if ty == FLOAT and kind not in ("f", "F"):
            raise Unsupported("PY2RS022", f"',' on a float without 'f' ({spec!r})", node)
        number = e if ty == INT else ir.Cast(operand=e, ty=FLOAT)
        digits = int(prec or 6) if kind in ("f", "F") else 0
        value = ir.Cast(operand=number, ty=FLOAT) if ty == INT and kind in ("f", "F") else e
        if kind in ("f", "F"):
            grouped = ir.rt("group_float", value, ir.lit("int", digits, INT), ty=STR)
        else:
            grouped = ir.rt("group_int", e, ty=STR)
        layout = f"{fill or ''}{align or '>'}{width}" if width else ""
        return layout, grouped
    lit = ir.lit_int(e)
    if kind in ("x", "X", "b", "o") and (lit is None or lit < 0):
        raise Unsupported(
            "PY2RS022",
            "hex/octal/binary of an int that may be negative (Rust prints two's complement)",
            node,
        )
    if ty == FLOAT and prec is not None and kind not in ("f", "F"):
        raise Unsupported(
            "PY2RS022", f"float precision without 'f' ({spec!r}) means significant digits", node
        )
    if kind in ("f", "F"):
        if ty not in (INT, FLOAT):
            raise Unsupported("PY2RS022", f"format spec {spec!r} on {ty.rust()}", node)
        prec = prec or "6"
        if ty == INT:
            e = ir.Cast(operand=e, ty=FLOAT)
        else:  # nan and inf are spelled differently
            e = ir.Call(func=ir.Path(path="rt::Fixed"), args=[e], ty=FLOAT)
    elif (ty == FLOAT and kind is None and prec is None) or ty == BOOL:
        e = display(lw, e, node)
    if width and not align and (ty in (INT, FLOAT)):
        align = ">"
    out = (f"{fill or ''}{align}" if align else "") + (sign or "") + ("0" if zero else "")
    out += (
        (width or "")
        + (f".{prec}" if prec else "")
        + (kind if kind in ("x", "X", "b", "o") else "")
    )
    return out, e


def piece(lw: Lowerer, node: ast.FormattedValue) -> tuple[str, ir.RExpr]:
    """(placeholder, argument) for one `{expr!c:spec}` field."""
    e = lw.expr(node.value)
    ty = peel(e.ty)
    if node.conversion == ord("r"):
        if ty == STR:
            return "{}", ir.rt("repr_str", lw.as_str(e), ty=STR)
        if ty == INT:
            return "{}", e
        raise Unsupported("PY2RS022", f"!r on a value of type {ty.rust()}", node)
    if node.conversion not in (-1, ord("s")):
        raise Unsupported("PY2RS022", "!a conversion", node)
    spec = ""
    if node.format_spec is not None:
        assert isinstance(node.format_spec, ast.JoinedStr)
        parts = [p.value for p in node.format_spec.values if isinstance(p, ast.Constant)]
        if len(parts) != len(node.format_spec.values):
            raise Unsupported("PY2RS022", "nested format spec", node)
        spec = "".join(str(p) for p in parts)
    if spec:
        rspec, e = _rust_spec(lw, spec, e, node)
        return "{:" + rspec + "}", e
    return "{}", display(lw, e, node)


def joined(lw: Lowerer, node: ast.JoinedStr) -> ir.RExpr:
    text: list[str] = []
    args: list[ir.RExpr] = []
    for part in node.values:
        if isinstance(part, ast.Constant):
            text.append(str(part.value).replace("{", "{{").replace("}", "}}"))
        elif isinstance(part, ast.FormattedValue):
            placeholder, arg = piece(lw, part)
            if (
                placeholder == "{}"
                and isinstance(arg, ir.Macro)
                and arg.name == "format"
                and arg.template is not None
            ):
                text.append(arg.template)
                args.extend(arg.args)
            else:
                text.append(placeholder)
                args.append(arg)
    if not args:
        literal = "".join(str(p.value) for p in node.values if isinstance(p, ast.Constant))
        return ir.lit("str", literal, STR)
    if (
        text == ["{}"]
        and len(args) == 1
        and peel(args[0].ty) == STR
        and not isinstance(args[0], ir.Lit)
    ):
        return args[0]
    if len(args) > 1 and any(isinstance(n, ir.Ref) and n.mut for n in ir.walk(args)):
        return _sequenced(text, args)
    return ir.Macro(name="format", args=args, template="".join(text), ty=STR)


def _sequenced(text: list[str], args: list[ir.RExpr]) -> ir.RExpr:
    """`format!` borrows all its arguments at once, which a `&mut` argument cannot share. Python
    evaluates the fields left to right, so each one is formatted into its own String first."""
    holes = [i for i, t in enumerate(text) if t.startswith("{") and not t.startswith("{{")]
    stmts: list[ir.RStmt] = []
    temps: list[ir.RExpr] = []
    for n, (hole, arg) in enumerate(zip(holes, args, strict=True)):
        name = f"field_{n}"
        stmts.append(
            ir.Let(ir.PVar(name), None, ir.Macro(name="format", args=[arg], template=text[hole]))
        )
        temps.append(ir.Var(name=name, ty=STR))
        text[hole] = "{}"
    done = ir.Macro(name="format", args=temps, template="".join(text), ty=STR)
    return ir.BlockX(stmts=stmts, tail=done, ty=STR)
