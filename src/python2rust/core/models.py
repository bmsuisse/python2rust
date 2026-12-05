"""Classes -> Rust items: Pydantic models, dataclasses, TypedDict, NamedTuple, Enums.

Everything a class does beyond data (methods, validators, plain classes) becomes a TODO.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field

from . import ir
from .context import Ctx, EnumInfo, FieldInfo, ModelInfo
from .diagnostics import rust_escape
from .exprs import ExprLowerer
from .funcs import item_todo
from .lowerer import Unsupported
from .names import camel, snake
from .rtypes import RType, T, option
from .types import ENUM_DERIVES, TypeMapper, dotted

ENUM_BASES = {"Enum", "StrEnum", "IntEnum", "IntFlag", "Flag", "ReprEnum"}
CONSTRAINTS = ("ge", "le", "gt", "lt", "min_length", "max_length", "pattern", "multiple_of", "min_items", "max_items")
VALIDATORS = {"field_validator", "model_validator", "validator", "root_validator", "computed_field", "property"}
DEFAULT_TYPES = {"String", "i64", "f64", "bool", "Vec", "HashMap", "HashSet", "Option"}
FACTORIES = {"list", "dict", "set"}


@dataclass
class ClassResult:
    items: list[ir.Item] = field(default_factory=list)
    is_model: bool = False
    methods: int = 0


def _bases(node: ast.ClassDef) -> list[str]:
    return [dotted(b).split(".")[-1] for b in node.bases]


def _is_dataclass(node: ast.ClassDef) -> bool:
    return any(dotted(d.func if isinstance(d, ast.Call) else d).split(".")[-1] == "dataclass" for d in node.decorator_list)


def classify(ctx: Ctx, node: ast.ClassDef) -> str:
    bases = _bases(node)
    if ENUM_BASES & set(bases):
        return "enum"
    if "TypedDict" in bases:
        return "typeddict"
    if "NamedTuple" in bases:
        return "namedtuple"
    if "BaseModel" in bases or any(b in ctx.models for b in bases):
        return "model"
    return "dataclass" if _is_dataclass(node) else "plain"


def register_class(ctx: Ctx, node: ast.ClassDef) -> None:
    """Pre-pass: make the Rust name visible to annotations that appear before the class."""
    kind = classify(ctx, node)
    if kind == "enum":
        ctx.enums[node.name] = EnumInfo(camel(node.name))
    elif kind != "plain":
        ctx.models[node.name] = ModelInfo(camel(node.name))


def lower_class(ctx: Ctx, mapper: TypeMapper, node: ast.ClassDef) -> ClassResult:
    kind = classify(ctx, node)
    out = ClassResult()
    for d in node.decorator_list:
        if not (_is_dataclass(node) and dotted(d.func if isinstance(d, ast.Call) else d).split(".")[-1] == "dataclass"):
            out.items.append(item_todo(ctx, "PY2RS014", d, f"decorator @{ast.unparse(d)}", "decorator"))
    methods = [s for s in node.body if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))]
    out.methods = len(methods)
    if kind == "plain":
        out.items.append(item_todo(ctx, "PY2RS013", node, f"class {node.name}", "class"))
        return out
    out.is_model = True
    out.items += _enum(ctx, node) if kind == "enum" else _struct(ctx, mapper, node, kind)
    for m in methods:
        code = "PY2RS018" if any(dotted(d.func if isinstance(d, ast.Call) else d).split(".")[-1] in VALIDATORS for d in m.decorator_list) else "PY2RS013"
        out.items.append(item_todo(ctx, code, m, f"method {node.name}.{m.name}", "method"))
    return out


def _docstring(node: ast.ClassDef) -> list[str]:
    first = node.body[0] if node.body else None
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
        return [ln.rstrip() for ln in first.value.value.strip().splitlines()]
    return []


# -- enums --------------------------------------------------------------------------------
def _enum(ctx: Ctx, node: ast.ClassDef) -> list[ir.Item]:
    info = ctx.enums[node.name]
    bases = set(_bases(node))
    is_str = bool({"StrEnum", "str"} & bases)
    variants: list[ir.Variant] = []
    extra: list[ir.Item] = []
    counter, taken = 0, set()
    for stmt in node.body:
        if not (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name)):
            continue
        member = stmt.targets[0].id
        if member.startswith("_"):
            continue
        value = _enum_value(stmt.value, member, is_str, counter)
        if value is None:
            extra.append(item_todo(ctx, "PY2RS037", stmt, f"enum member {node.name}.{member}", "enum"))
            continue
        vname = camel(member)
        while vname in taken:
            vname += "_"
        taken.add(vname)
        info.members[member] = vname
        if isinstance(value, int):
            counter = value + 1
            variants.append(ir.Variant(vname, discriminant=str(value)))
            ctx.col.diag("PY2RS009", stmt, f"{node.name}.{member} serialises by variant name, not by value {value}", severity="info")
        else:
            attrs = [f'#[serde(rename = "{rust_escape(value)}")]'] if value != vname else []
            variants.append(ir.Variant(vname, attrs=attrs))
    return [ir.EnumDef(info.rust, variants, ENUM_DERIVES, _docstring(node)), *extra]


def _enum_value(node: ast.expr, member: str, is_str: bool, counter: int) -> str | int | None:
    if isinstance(node, ast.Call) and dotted(node.func).split(".")[-1] == "auto":
        return member.lower() if is_str else counter + 1
    if isinstance(node, ast.Constant) and isinstance(node.value, (str, int)) and not isinstance(node.value, bool):
        return node.value
    return None


# -- structs ------------------------------------------------------------------------------
@dataclass
class _Flags:
    forbid: bool = False
    populate_by_name: bool = False
    total: bool = True


def _config_flags(node: ast.ClassDef) -> _Flags:
    flags = _Flags(total=not any(k.arg == "total" and isinstance(k.value, ast.Constant) and k.value.value is False for k in node.keywords))
    for stmt in node.body:
        if isinstance(stmt, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "model_config" for t in stmt.targets):
            kws = {k.arg: k.value for k in stmt.value.keywords} if isinstance(stmt.value, ast.Call) else {}
            extra = kws.get("extra")
            flags.forbid = isinstance(extra, ast.Constant) and extra.value == "forbid"
            pbn = kws.get("populate_by_name")
            flags.populate_by_name = isinstance(pbn, ast.Constant) and bool(pbn.value)
    return flags


def _struct(ctx: Ctx, mapper: TypeMapper, node: ast.ClassDef, kind: str) -> list[ir.Item]:
    info = ctx.models[node.name]
    flags = _config_flags(node)
    fields: list[ir.Field] = []
    extra: list[ir.Item] = []
    for base in _bases(node):  # inherited fields come first, like in Python
        parent = ctx.models.get(base)
        if parent and parent is not info:
            info.fields.update(parent.fields)
            fields += list(getattr(parent, "ir_fields", []))
    for stmt in node.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            built = _field(ctx, mapper, info, node.name, stmt, flags, kind)
            if built:
                fields.append(built[0])
                extra += built[1]
        elif isinstance(stmt, ast.ClassDef):
            extra.append(item_todo(ctx, "PY2RS018", stmt, f"nested class {node.name}.{stmt.name}", "class"))
        elif isinstance(stmt, ast.Assign) and not any(isinstance(t, ast.Name) and t.id == "model_config" for t in stmt.targets):
            extra.append(item_todo(ctx, "PY2RS013", stmt, f"class attribute in {node.name}", "class"))
    info.ir_fields = list(fields)  # type: ignore[attr-defined]
    derives = ["Debug", "Clone", "Serialize", "Deserialize"] + (["ToSchema"] if ctx.cfg.utoipa else [])
    attrs = ["#[serde(deny_unknown_fields)]"] if flags.forbid else []
    struct = ir.Struct(info.rust, fields, derives, _docstring(node), attrs, "pub ")
    return [struct, *mapper.flush(), *extra]


def _field_call(node: ast.expr | None) -> ast.Call | None:
    if isinstance(node, ast.Call) and dotted(node.func).split(".")[-1] in ("Field", "field"):
        return node
    return None


def _field(
    ctx: Ctx, mapper: TypeMapper, info: ModelInfo, struct: str, stmt: ast.AnnAssign, flags: _Flags, kind: str
) -> tuple[ir.Field, list[ir.Item]] | None:
    assert isinstance(stmt.target, ast.Name)
    py = stmt.target.id
    head = dotted(stmt.annotation.value if isinstance(stmt.annotation, ast.Subscript) else stmt.annotation).split(".")[-1]
    if head == "ClassVar":
        return None
    ty, meta = mapper.map_meta(stmt.annotation, f"{struct}_{py}")
    kw: dict[str, ast.expr] = {}
    notes: list[str] = []
    for m in meta:
        call = _field_call(m)
        if call:
            kw.update({k.arg: k.value for k in call.keywords if k.arg})
        else:
            notes.append(ast.unparse(m))
    call = _field_call(stmt.value)
    if call:
        kw.update({k.arg: k.value for k in call.keywords if k.arg})
        if call.args and not (isinstance(call.args[0], ast.Constant) and call.args[0].value is Ellipsis):
            kw.setdefault("default", call.args[0])
    default = kw.get("default") if call or meta else None
    if stmt.value is not None and not call:
        default = stmt.value
    factory = kw.get("default_factory")
    optional_by_absence = head == "NotRequired" or (kind == "typeddict" and not flags.total)
    attrs: list[str] = []
    extra: list[ir.Item] = []
    default_expr: str | None = None
    is_none = isinstance(default, ast.Constant) and default.value is None
    if optional_by_absence or is_none:
        if ty.name != "Option":
            ctx.col.diag("PY2RS009", stmt, f"{struct}.{py} becomes Option (default None / not required)", severity="info")
        ty = option(ty)
        attrs += ["default", 'skip_serializing_if = "Option::is_none"']
        default_expr = "None"
    elif default is not None or factory is not None:
        attr, default_expr, extra = _default(ctx, mapper, struct, py, default, factory, ty)
        attrs.append(attr)
    docs = []
    if "description" in kw and isinstance(kw["description"], ast.Constant):
        docs.append(str(kw["description"].value))
    constraints = [f"{k}={ast.unparse(kw[k])}" for k in CONSTRAINTS if k in kw] + notes
    if constraints:
        docs.append("constraints (not enforced): " + ", ".join(constraints))
        ctx.col.diag("PY2RS017", stmt, f"{struct}.{py}: {', '.join(constraints)}", construct=py)
    if isinstance(kw.get("exclude"), ast.Constant) and kw["exclude"].value:
        attrs.append("skip_serializing")
    rust = snake(py)
    alias = kw.get("alias")
    wire = alias.value if isinstance(alias, ast.Constant) and isinstance(alias.value, str) else py
    if wire != rust:
        attrs.insert(0, f'rename = "{rust_escape(wire)}"')
        if wire != py and flags.populate_by_name:
            attrs.insert(1, f'alias = "{rust_escape(py)}"')
    info.fields[py] = FieldInfo(py, rust, ty, default_expr)
    serde = [f"#[serde({', '.join(attrs)})]"] if attrs else []
    return ir.Field(rust, ty.rust(), docs, serde), extra


def _emptyish(node: ast.expr | None, ty: RType) -> bool:
    if node is None or ty.name not in DEFAULT_TYPES:
        return False
    if isinstance(node, ast.Constant):
        return node.value in ("", 0, 0.0, False) and not isinstance(node.value, type(None)) and type(node.value) is not float or node.value == 0.0
    if isinstance(node, (ast.List, ast.Set, ast.Tuple)):
        return not node.elts
    return isinstance(node, ast.Dict) and not node.keys


def _default(ctx: Ctx, mapper: TypeMapper, struct: str, py: str, default: ast.expr | None, factory: ast.expr | None, ty: RType) -> tuple[str, str, list[ir.Item]]:
    """(serde attribute, Rust default expression, helper items) for a field default."""
    if factory is not None and isinstance(factory, ast.Name) and factory.id in FACTORIES and ty.name in DEFAULT_TYPES:
        return "default", "Default::default()", []
    if default is not None and _emptyish(default, ty):
        return "default", "Default::default()", []
    source = default
    if factory is not None:
        source = factory.body if isinstance(factory, ast.Lambda) else ast.Call(func=factory, args=[], keywords=[])
        ast.copy_location(source, factory)
        ast.fix_missing_locations(source)
    fn = f"default_{snake(struct)}_{snake(py)}"
    lw = ExprLowerer(ctx, mapper)
    try:
        code = lw.coerce(lw.expr(source), ty).code  # type: ignore[arg-type]
    except Unsupported as exc:
        marker = ctx.col.todo(exc.code, exc.node or source, f"default of {struct}.{py}: {exc.construct}", kind="expr")
        code = f'todo!("{rust_escape(marker)}")'
    helper = ir.Raw([f"fn {fn}() -> {ty.rust()} {{", f"    {code}", "}"])
    return f'default = "{fn}"', f"{fn}()", [helper]
