"""f-strings and str() -> format!, with Python's formatting rules for common specs."""

from __future__ import annotations

import ast
import re

from .diagnostics import rust_escape
from .lowerer import Lowerer, Unsupported
from .rtypes import BOOL, FLOAT, INT, STR, RE

SPEC = re.compile(r"^(?:(.)?([<>^]))?([+-])?(0)?(\d+)?(?:\.(\d+))?([dfFsxXbo])?$")


def display(lw: Lowerer, e: RE, node: ast.AST | None) -> str:
    """Code that yields `str(e)` for use as a format! argument."""
    e = lw.val(e)
    if e.ty in (STR, INT):
        return e.code
    if e.ty == FLOAT:
        return f"py::fmt_float({e.code})"
    if e.ty == BOOL:
        return f"py::fmt_bool({e.code})"
    raise Unsupported("PY2RS022", f"str() of a value of type {e.ty.rust()}", node)


def _rust_spec(spec: str, e: RE, node: ast.AST | None) -> tuple[str, RE]:
    m = SPEC.match(spec)
    if not m:
        raise Unsupported("PY2RS022", f"format spec {spec!r}", node)
    fill, align, sign, zero, width, prec, kind = m.groups()
    if fill in ("{", "}"):
        raise Unsupported("PY2RS022", f"format spec {spec!r}", node)
    if kind in ("f", "F"):
        if e.ty not in (INT, FLOAT):
            raise Unsupported("PY2RS022", f"format spec {spec!r} on {e.ty.rust()}", node)
        prec = prec or "6"
        if e.ty == INT:
            e = RE(f"{e.paren()} as f64", FLOAT, atom=False)
    elif e.ty == FLOAT and kind is None and prec is None:
        e = RE(f"py::fmt_float({e.code})", STR)
    elif e.ty == BOOL:
        e = RE(f"py::fmt_bool({e.code})", STR)
    numeric = e.ty in (INT, FLOAT) or e.code.startswith("py::fmt_float")
    if numeric and width and not align:
        align = ">"
    out = (f"{fill or ''}{align}" if align else "") + (sign or "") + ("0" if zero else "")
    out += (width or "") + (f".{prec}" if prec else "") + (kind if kind in ("x", "X", "b", "o") else "")
    return out, e


def piece(lw: Lowerer, node: ast.FormattedValue) -> tuple[str, str]:
    """(placeholder, argument) for one `{expr!c:spec}` field."""
    e = lw.val(lw.expr(node.value))
    if node.conversion == ord("r"):
        if e.ty != STR and e.ty != INT:
            raise Unsupported("PY2RS022", f"!r on a value of type {e.ty.rust()}", node)
        arg = f"py::repr_str({lw.as_str(e)})" if e.ty == STR else e.code
        return "{}", arg
    if node.conversion not in (-1, ord("s")):
        raise Unsupported("PY2RS022", "!a conversion", node)
    spec = ""
    if node.format_spec is not None:
        parts = node.format_spec.values  # type: ignore[attr-defined]
        if not all(isinstance(p, ast.Constant) for p in parts):
            raise Unsupported("PY2RS022", "nested format spec", node)
        spec = "".join(str(p.value) for p in parts)  # type: ignore[attr-defined]
    if spec:
        rspec, e = _rust_spec(spec, e, node)
        return "{:" + rspec + "}", e.code
    return "{}", display(lw, e, node)


def joined(lw: Lowerer, node: ast.JoinedStr) -> RE:
    text: list[str] = []
    args: list[str] = []
    for part in node.values:
        if isinstance(part, ast.Constant):
            text.append(str(part.value).replace("{", "{{").replace("}", "}}"))
        elif isinstance(part, ast.FormattedValue):
            placeholder, arg = piece(lw, part)
            text.append(placeholder)
            args.append(arg)
    fmt = rust_escape("".join(text))
    if not args:
        literal = "".join(str(p.value) for p in node.values if isinstance(p, ast.Constant))
        return RE(f'"{rust_escape(literal)}"', STR, ref="&", lit=("str", literal))
    return RE(f'format!("{fmt}", {", ".join(args)})', STR)
