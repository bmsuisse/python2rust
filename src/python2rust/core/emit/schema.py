"""Pydantic/dataclass metadata -> utoipa attributes, and the `api_docs.rs` registry."""

from __future__ import annotations

import ast
from collections.abc import Mapping, Sequence

from ..diagnostics import rust_escape
from ..ir import nodes as ir
from ..ir.rtypes import MAP, SET, SHARED, STR, RType, option, peel

# Python constraint keyword -> utoipa attribute (min/max_length become *_items on collections).
CONSTRAINT_ATTRS = {
    "ge": "minimum", "le": "maximum", "gt": "exclusive_minimum", "lt": "exclusive_maximum",
    "multiple_of": "multiple_of", "pattern": "pattern", "min_length": "min_length",
    "max_length": "max_length", "min_items": "min_items", "max_items": "max_items",
}  # fmt: skip
ANNOTATED_TYPES = {
    "Ge": "ge",
    "Gt": "gt",
    "Le": "le",
    "Lt": "lt",
    "MinLen": "min_length",
    "MaxLen": "max_length",
    "MultipleOf": "multiple_of",
}
NATIVE = ("chrono::", "uuid::")  # utoipa knows these through its `chrono`/`uuid` features


def literal_text(node: ast.expr | None) -> str | None:
    """Rust text of a scalar literal (numbers, strings, bools), else None."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        inner = literal_text(node.operand)
        return f"-{inner}" if inner and inner[0].isdigit() else None
    if isinstance(node, ast.Constant):
        v = node.value
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, (int, float)):
            return repr(v)
        if isinstance(v, str):
            return f'"{rust_escape(v)}"'
    return None


def _first_example(kw: Mapping[str, ast.expr]) -> ast.expr | None:
    if "example" in kw:
        return kw["example"]
    examples = kw.get("examples")
    if isinstance(examples, (ast.List, ast.Tuple)) and examples.elts:
        return examples.elts[0]
    extra = kw.get("json_schema_extra")
    if isinstance(extra, ast.Dict):
        for k, v in zip(extra.keys, extra.values, strict=False):
            if isinstance(k, ast.Constant) and k.value == "example":
                return v
    return None


def _object(ty: RType) -> RType:
    """`ty` with serde_json::Value spelled `Object`, the name utoipa's `value_type` understands."""
    if ty.name == "serde_json::Value":
        return RType("Object")
    return RType(ty.name, tuple(_object(a) for a in ty.args))


def _unshared(ty: RType) -> RType:
    while ty.name == SHARED:
        ty = ty.args[0]
    return RType(ty.name, tuple(_unshared(a) for a in ty.args))


def value_type(ty: RType) -> list[ir.Arg]:
    """`value_type`/`format` attributes for types utoipa cannot derive (Value, bytes)."""
    if "rt::Shared<" in ty.rust():  # utoipa knows the value, not the handle around it
        plain = _unshared(ty)
        extra = value_type(plain)
        return extra or [("value_type", plain)]
    if "serde_json::Value" in ty.rust():
        return [("value_type", _object(ty))]
    inner = peel(ty.args[0]) if ty.name == "Option" else ty
    if inner.name == "Vec" and inner.args and inner.args[0].name == "u8":
        wire = RType("Option", (STR,)) if ty.name == "Option" else STR
        return [("value_type", wire), ("format", ir.Ident("Binary"))]
    return []


def literal_value(node: ast.expr | None) -> int | float | str | bool | None:
    """The value of a scalar literal (numbers, strings, bools, negated numbers), else None."""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        inner = literal_value(node.operand)
        return -inner if isinstance(inner, int | float) and not isinstance(inner, bool) else None
    if isinstance(node, ast.Constant) and isinstance(node.value, int | float | str | bool):
        return node.value
    return None


def field_items(
    ty: RType, kw: Mapping[str, ast.expr], default: ast.expr | None
) -> tuple[list[ir.Arg], list[str]]:
    """(attribute args, constraints that serde will not enforce) for one field."""
    inner = ty.args[0] if ty.name == "Option" else ty
    on_collection = peel(inner).name in ("Vec", SET, MAP)
    items: list[ir.Arg] = []
    constraints: list[str] = []
    for py, attr in CONSTRAINT_ATTRS.items():
        value = literal_value(kw.get(py))
        if value is None:
            continue
        constraints.append(f"{py}={value!r}")
        if on_collection and py in ("min_length", "max_length"):
            attr = attr.replace("length", "items")
        items.append((attr, value))
    scalar = peel(inner) == STR or peel(inner).name in ("i64", "f64", "bool")
    shown = literal_value(default)
    if shown is not None and scalar:
        items.append(("default", shown))
    example = literal_value(_first_example(kw))
    if example is not None:
        items.append(("example", example))
    deprecated = kw.get("deprecated")
    if isinstance(deprecated, ast.Constant) and deprecated.value:
        items.append(("deprecated", None))
    return items + value_type(ty), constraints


def operation_attr(op: object) -> str:
    """`#[utoipa::path(...)]` for an `ir.Operation` (the 0.2 route frontend fills these in)."""
    assert isinstance(op, ir.Operation)
    parts = [op.method.lower(), f'path = "{rust_escape(op.path)}"']
    if op.operation_id:
        parts.append(f'operation_id = "{rust_escape(op.operation_id)}"')
    if op.tag:
        parts.append(f'tag = "{rust_escape(op.tag)}"')
    if op.params:
        rendered = []
        for p in op.params:
            ty = p.ty if p.required or p.ty.name == "Option" else option(p.ty)
            desc = f', description = "{rust_escape(p.description)}"' if p.description else ""
            rendered.append(f'("{p.name}" = {ty.rust()}, {p.location.capitalize()}{desc})')
        parts.append(f"params({', '.join(rendered)})")
    if op.request_body is not None:
        parts.append(f"request_body = {op.request_body.rust()}")
    rows = []
    for r in op.responses:
        body = f", body = {r.body.rust()}" if r.body is not None else ""
        rows.append(f'(status = {r.status}, description = "{rust_escape(r.description)}"{body})')
    if rows:
        parts.append(f"responses({', '.join(rows)})")
    if op.security:
        parts.append(f"security({', '.join(f'("{s}" = [])' for s in op.security)})")
    return f"#[utoipa::path({', '.join(parts)})]"


def render_api_docs(
    modules: Mapping[str, Sequence[str]], root: str = "crate", name: str = "ApiDoc"
) -> str:
    """The `api_docs.rs` registry: an OpenApi derive listing every generated schema."""
    paths = [
        f"{root}::{mod}::{schema}" for mod, schemas in sorted(modules.items()) for schema in schemas
    ]
    listing = ",\n            ".join(paths)
    return (
        "use utoipa::OpenApi;\n\n"
        "#[derive(OpenApi)]\n"
        f"#[openapi(components(schemas(\n            {listing}\n)))]\n"
        f"pub struct {name};\n"
    )
