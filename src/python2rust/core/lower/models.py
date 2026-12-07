"""Classes -> Rust items: Pydantic models, dataclasses, TypedDict, NamedTuple, Enums, NewType.

Everything a class does beyond data (methods, validators, plain classes) becomes a TODO.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

from ..emit.schema import ANNOTATED_TYPES, field_items
from ..frontend.names import camel, const_name, snake, wire_name
from ..ir import nodes as ir
from ..ir.rtypes import MAP, SET, STR, RType, T, option
from ..ir.types import ENUM_DERIVES, TypeMapper, dotted
from ..passes import ownership
from ..passes.raises import BUILTIN_PARENTS, kind_ref
from . import classes as class_lower
from . import traits as trait_lower
from .calls import CallLowerer
from .context import Ctx, EnumInfo, FieldInfo, ModelInfo
from .funcs import docstring, todo_item
from .lowerer import Unsupported
from .validation import FieldPlan, ModelFlags, plan_field, read_config

ENUM_BASES = {"Enum", "StrEnum", "IntEnum", "IntFlag", "Flag", "ReprEnum"}
TRAIT_BASES = {"ABC", "Protocol"}
ORM_BASES = {"DeclarativeBase", "SQLModel"}
SQLX_SCALARS = frozenset(
    {
        "String",
        "i64",
        "f64",
        "bool",
        "uuid::Uuid",
        "chrono::DateTime<chrono::Utc>",
        "chrono::NaiveDate",
    }
)
CONSTRAINTS = (
    "ge",
    "le",
    "gt",
    "lt",
    "min_length",
    "max_length",
    "pattern",
    "multiple_of",
    "min_items",
    "max_items",
)
VALIDATORS = {
    "field_validator",
    "model_validator",
    "validator",
    "root_validator",
    "computed_field",
    "property",
}
DEFAULT_TYPES = {"String", "i64", "f64", "bool", "Vec", MAP, SET}
FACTORIES = {"list", "dict", "set"}


@dataclass
class ClassResult:
    items: list[ir.Item] = field(default_factory=list)
    is_model: bool = False
    methods: int = 0
    deferred: class_lower.DeferredImpl | trait_lower.DeferredTrait | None = None


def _tail(node: ast.expr) -> str:
    return dotted(node.func if isinstance(node, ast.Call) else node).split(".")[-1]


def _bases(node: ast.ClassDef) -> list[str]:
    return [dotted(b).split(".")[-1] for b in node.bases]


def _frozen_config(node: ast.ClassDef) -> bool:
    """`model_config = ConfigDict(frozen=True)` in the class body (inheritance is not followed)."""
    for stmt in node.body:
        if isinstance(stmt, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "model_config" for t in stmt.targets
        ):
            value = stmt.value
            if isinstance(value, ast.Call):
                return any(k.arg == "frozen" and _const(k.value) is True for k in value.keywords)
    return False


def _frozen_dataclass(node: ast.ClassDef) -> bool:
    return any(
        isinstance(d, ast.Call)
        and _tail(d) == "dataclass"
        and any(k.arg == "frozen" and _const(k.value) is True for k in d.keywords)
        for d in node.decorator_list
    )


def _is_dataclass(node: ast.ClassDef) -> bool:
    return any(_tail(d) == "dataclass" for d in node.decorator_list)


def _is_sqlx_field(ty: RType) -> bool:
    if ty.name == "Option" and ty.args:
        return _is_sqlx_field(ty.args[0])
    if ty.name == "Vec" and ty.args and ty.args[0].name == "u8":
        return True
    return ty.name in SQLX_SCALARS


def classify(ctx: Ctx, node: ast.ClassDef) -> str:
    bases = _bases(node)
    if ENUM_BASES & set(bases):
        return "enum"
    if "TypedDict" in bases:
        return "typeddict"
    if "NamedTuple" in bases:
        return "namedtuple"
    if TRAIT_BASES & set(bases) or any(
        k.arg == "metaclass" and _tail(k.value) == "ABCMeta" for k in node.keywords
    ):
        return "trait"
    if "DeclarativeBase" in bases and _only_docstring(node):
        return "orm_base"
    if (
        (ORM_BASES & set(bases))
        or any(b in ctx.orm_bases for b in bases)
        or any(b in ctx.models and ctx.models[b].source == "orm" for b in bases)
    ):
        return "orm"
    if ({"BaseModel", "BaseSettings"} & set(bases)) or any(
        b in ctx.models and ctx.models[b].source == "model" for b in bases
    ):
        return "model"
    if any(b in BUILTIN_PARENTS or b in ctx.exceptions for b in bases):
        return "exception"
    return "dataclass" if _is_dataclass(node) else "plain"


def register_class(ctx: Ctx, node: ast.ClassDef) -> None:
    """Pre-pass: make the Rust name visible to annotations that appear before the class."""
    kind = classify(ctx, node)
    if kind == "enum":
        ctx.enums[node.name] = EnumInfo(camel(node.name))
    elif kind == "trait":
        trait_lower.register_trait(ctx, node)
    elif kind == "orm_base":
        ctx.orm_bases.add(node.name)
    elif kind == "exception":
        ctx.exceptions[node.name] = _bases(node)[0]
    elif kind == "plain":
        class_lower.register_plain(ctx, node)
    else:
        info = ModelInfo(camel(node.name), source=kind)
        info.frozen = kind == "namedtuple" or _frozen_dataclass(node) or _frozen_config(node)
        ctx.models[node.name] = info


def lower_class(ctx: Ctx, mapper: TypeMapper, node: ast.ClassDef) -> ClassResult:
    kind = classify(ctx, node)
    if kind == "orm_base":
        return ClassResult()
    out = ClassResult()
    for d in node.decorator_list:
        if _tail(d) != "dataclass":
            out.items.append(
                todo_item(ctx, "PY2RS014", d, f"decorator @{ast.unparse(d)}", "decorator")
            )
    methods = [s for s in node.body if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))]
    out.methods = len(methods)
    if kind == "exception" and not methods and _only_docstring(node):
        out.is_model = True
        out.items.append(_exception_kind(ctx, node))
        return out
    if kind == "exception":
        out.items.append(todo_item(ctx, "PY2RS013", node, f"class {node.name}", "class"))
        return out
    if kind == "trait":
        trait_items, deferred_t = trait_lower.lower_trait_class(ctx, mapper, node)
        out.items += trait_items
        out.deferred = deferred_t
        out.is_model = True
        return out
    if kind == "plain":
        plain_items, deferred = class_lower.lower_plain_class(ctx, mapper, node)
        out.items += plain_items
        out.deferred = deferred
        out.is_model = node.name in ctx.models
        return out
    out.is_model = True
    out.items += _enum(ctx, node) if kind == "enum" else _struct(ctx, mapper, node, kind)
    if kind != "enum" and methods and node.name in ctx.models:
        deferred, method_todos = class_lower.prepare_methods(
            ctx, mapper, node, ctx.models[node.name]
        )
        out.items += method_todos
        out.deferred = deferred
    else:
        for m in methods:
            code = (
                "PY2RS018" if any(_tail(d) in VALIDATORS for d in m.decorator_list) else "PY2RS013"
            )
            out.items.append(todo_item(ctx, code, m, f"method {node.name}.{m.name}", "method"))
    return out


def _only_docstring(node: ast.ClassDef) -> bool:
    return all(
        isinstance(s, ast.Pass) or (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))
        for s in node.body
    )


def _exception_kind(ctx: Ctx, node: ast.ClassDef) -> ir.Item:
    """`class E(Base): pass` -> a node of the static exception-kind tree (see python2rust-rt)."""
    parent = kind_ref(ctx, _bases(node)[0])
    parent_ref = ir.Ref(operand=ir.Path(path=str(parent)))
    value = ir.StructLit(
        name="rt::ExcKind",
        fields=[
            ("name", ir.lit("str", node.name, STR)),
            ("parent", ir.Call(func=ir.Path(path="Some"), args=[parent_ref])),
        ],
    )
    return ir.Const(
        const_name(node.name), T("rt::ExcKind"), value, "static_plain", "pub ",
        docstring(node.body)[0], span=ir.span_of(node, ctx.col.file),
    )  # fmt: skip


def lower_newtype(ctx: Ctx, mapper: TypeMapper, node: ast.Assign) -> list[ir.Item]:
    """`UserId = NewType("UserId", int)` -> `#[serde(transparent)] struct UserId(pub i64);`"""
    call = node.value
    assert isinstance(call, ast.Call) and isinstance(node.targets[0], ast.Name)
    py = node.targets[0].id
    inner = mapper.map(call.args[1], camel(py)) if len(call.args) == 2 else None
    if inner is None:
        return [todo_item(ctx, "PY2RS004", node, f"NewType {py}")]
    info = ctx.models[py] = ModelInfo(camel(py), newtype=inner)
    derives = ctx.derives("Debug", "Clone", "PartialEq", "Serialize", "Deserialize")
    _register(ctx, info.rust)
    struct = ir.Struct(
        info.rust,
        [],
        derives,
        [],
        [ir.Attribute("serde", [("transparent", None)])],
        "pub ",
        inner,
        span=ir.span_of(node, ctx.col.file),
    )
    return [struct, *mapper.flush()]


def _register(ctx: Ctx, rust: str) -> None:
    if ctx.cfg.schema_enabled:
        ctx.schemas.append(rust)


# -- enums --------------------------------------------------------------------------------
def _enum(ctx: Ctx, node: ast.ClassDef) -> list[ir.Item]:
    info = ctx.enums[node.name]
    is_str = bool({"StrEnum", "str"} & set(_bases(node)))
    variants: list[ir.Variant] = []
    extra: list[ir.Item] = []
    counter, taken = 0, set()
    for stmt in node.body:
        if not (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
        ):
            continue
        member = stmt.targets[0].id
        if member.startswith("_"):
            continue
        value = _enum_value(stmt.value, member, is_str, counter)
        if value is None:
            extra.append(
                todo_item(ctx, "PY2RS037", stmt, f"enum member {node.name}.{member}", "enum")
            )
            continue
        vname = camel(member)
        while vname in taken:
            vname += "_"
        taken.add(vname)
        info.members[member] = vname
        if isinstance(value, int):
            counter = value + 1
            variants.append(ir.Variant(vname, discriminant=str(value)))
            ctx.col.diag(
                "PY2RS009",
                stmt,
                f"{node.name}.{member} serialises by variant name, not by value {value}",
                severity="info",
            )
        else:
            attrs = [ir.Attribute("serde", [("rename", value)])] if value != vname else []
            variants.append(ir.Variant(vname, attrs=attrs))
    doc = docstring(node.body)[0]
    _register(ctx, info.rust)
    return [
        ir.EnumDef(
            info.rust,
            variants,
            ctx.derives(*ENUM_DERIVES),
            doc,
            span=ir.span_of(node, ctx.col.file),
        ),
        *extra,
    ]


def _esc(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _enum_value(node: ast.expr, member: str, is_str: bool, counter: int) -> str | int | None:
    if isinstance(node, ast.Call) and dotted(node.func).split(".")[-1] == "auto":
        return member.lower() if is_str else counter + 1
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, (str, int))
        and not isinstance(node.value, bool)
    ):
        return node.value
    return None


# -- structs ------------------------------------------------------------------------------
def _struct(ctx: Ctx, mapper: TypeMapper, node: ast.ClassDef, kind: str) -> list[ir.Item]:
    if node.name not in ctx.models:  # a base class imported from another module made it a model
        register = ModelInfo(camel(node.name))
        register.frozen = _frozen_dataclass(node) or _frozen_config(node)
        ctx.models[node.name] = register
    info = ctx.models[node.name]
    parents = [ctx.models[b] for b in _bases(node) if b in ctx.models and ctx.models[b] is not info]
    inherited = next((p.config for p in parents if isinstance(p.config, ModelFlags)), None)
    flags = info.config = read_config(node, inherited)
    fields: list[ir.FieldDef] = []
    extra: list[ir.Item] = []
    for base in _bases(node):  # inherited fields come first, like in Python
        parent = ctx.models.get(base)
        if parent and parent is not info:
            info.fields.update(parent.fields)
            fields += parent.ir_fields
    orm_table: str | None = None
    for stmt in node.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            built = _field(
                ctx,
                mapper,
                info,
                node.name,
                stmt,
                flags,
                kind,
                "param" if node.name in ctx.cfg.query_models else "schema",
            )
            if built:
                fields = [f for f in fields if f.name != built[0].name]
                fields.append(built[0])
                extra += built[1]
        elif isinstance(stmt, ast.ClassDef):
            extra.append(
                todo_item(ctx, "PY2RS018", stmt, f"nested class {node.name}.{stmt.name}", "class")
            )
        elif isinstance(stmt, ast.Assign) and not any(
            isinstance(t, ast.Name) and t.id == "model_config" for t in stmt.targets
        ):
            if kind == "orm" and any(
                isinstance(t, ast.Name) and t.id in ("__tablename__", "__table_args__")
                for t in stmt.targets
            ):
                if (
                    any(isinstance(t, ast.Name) and t.id == "__tablename__" for t in stmt.targets)
                    and isinstance(stmt.value, ast.Constant)
                    and isinstance(stmt.value.value, str)
                ):
                    orm_table = stmt.value.value
                continue
            extra.append(
                todo_item(ctx, "PY2RS013", stmt, f"class attribute in {node.name}", "class")
            )
    info.ir_fields = list(fields)
    info.source = kind
    info.frozen = (
        info.frozen or flags.frozen or any(p.frozen for p in parents) or _frozen_dataclass(node)
    )
    if flags.problems:
        info.unchecked = True
        extra += [
            todo_item(ctx, "PY2RS018", node, f"{node.name}: {p}", "config") for p in flags.problems
        ]
    for p in parents:  # what a base class does not do, the subclass does not do either
        if p.dirty or p.unchecked:
            ctx.col.diag(
                "PY2RS018",
                node,
                f"{node.name} inherits untranslated or unenforced behaviour from {p.rust}",
                construct=node.name,
            )
    info.unchecked = info.unchecked or any(p.unchecked for p in parents)
    info.validated = info.validated or any(p.validated for p in parents)
    info.inexact = info.inexact or any(p.inexact for p in parents)
    info.unchecked = info.unchecked or any(
        isinstance(s, ast.FunctionDef | ast.AsyncFunctionDef)
        and any(_tail(d) in VALIDATORS - {"property"} for d in s.decorator_list)
        for s in node.body
    )
    info.binary = any("Vec<u8>" in f.ty.rust() for f in fields)
    info.aliased = info.aliased or any(p.aliased for p in parents)
    attrs = [ir.Attribute("serde", [("deny_unknown_fields", None)])] if flags.forbid else []
    derives = ["Debug", "Clone", "PartialEq", "Serialize", "Deserialize"]  # == compares fields
    if kind == "orm" and fields and all(_is_sqlx_field(f.ty) for f in fields):
        derives.append("sqlx::FromRow")
    if ctx.cfg.schema_enabled and node.name in ctx.cfg.query_models:
        derives.append("IntoParams")
        attrs.append(ir.Attribute("into_params", [("parameter_in", ir.Ident("Query"))]))
    else:
        derives = ctx.derives(*derives)
        _register(ctx, info.rust)
    docs = docstring(node.body)[0]
    if orm_table:
        docs = [*docs, f"SQL table: `{orm_table}`"]
    if _is_generic(node) or any(re.search(rf"\b{info.rust}\b", f.ty.rust()) for f in fields):
        extra.append(
            todo_item(ctx, "PY2RS048", node, f"recursive or generic model {node.name}", "class")
        )
    wire = kind == "model" and node.name not in ctx.cfg.query_models
    if wire and ctx.cfg.vendor_runtime:  # the vendored runtime has no optional features
        ctx.col.diag(
            "PY2RS043",
            node,
            f"{node.name} accepts JSON arrays and duplicate keys, unlike Pydantic",
            severity="info",
            construct=node.name,
        )
        wire = False
    struct = ir.Struct(
        info.rust,
        fields,
        derives,
        docs,
        attrs,
        "pub ",
        span=ir.span_of(node, ctx.col.file),
    )
    if not wire:
        return [struct, *mapper.flush(), *extra]
    # Pydantic only accepts a JSON object, and the last of duplicate keys wins. serde's derive
    # accepts arrays and rejects duplicates, so the public struct reads through `Object<Wire>`.
    ctx.features.add("pydantic")
    taken = {m.rust for m in ctx.models.values()} | set(ctx.enums) | set(ctx.exceptions)
    wname = f"__{info.rust}Wire"  # module-private; a user class cannot be called that
    while wname in taken:
        wname += "_"
    wire_fields = [
        ir.FieldDef(f.name, f.ty, [], [a for a in f.attrs if a.name == "serde"]) for f in fields
    ]
    wire_struct = ir.Struct(wname, wire_fields, ["Deserialize"], [], attrs, "")
    struct.attrs = [ir.Attribute("serde", [("from", f"rt::pydantic::Object<{wname}>")])]
    impl = ir.WireImpl(info.rust, wname, [f.name for f in fields])
    return [struct, wire_struct, impl, *mapper.flush(), *extra]


def _is_generic(node: ast.ClassDef) -> bool:
    return bool(getattr(node, "type_params", None)) or any(
        dotted(b.value if isinstance(b, ast.Subscript) else b).split(".")[-1] == "Generic"
        for b in node.bases
    )


def _const(node: ast.expr | None) -> object:
    """The value of a literal keyword argument, else None."""
    return node.value if isinstance(node, ast.Constant) else None


def _constraint_call(node: ast.expr) -> ast.Call | None:
    """`StringConstraints(...)`, `annotated_types.Ge(1)` and friends inside Annotated[...]."""
    if isinstance(node, ast.Call) and (
        _tail(node) in ANNOTATED_TYPES or _tail(node) == "StringConstraints"
    ):
        return node
    return None


def _field_call(node: ast.expr | None) -> ast.Call | None:
    if isinstance(node, ast.Call) and dotted(node.func).split(".")[-1] in (
        "Field",
        "field",
        "mapped_column",
    ):
        return node
    return None


def _field(
    ctx: Ctx,
    mapper: TypeMapper,
    info: ModelInfo,
    struct: str,
    stmt: ast.AnnAssign,
    flags: ModelFlags,
    kind: str,
    attr: str = "schema",
) -> tuple[ir.FieldDef, list[ir.Item]] | None:
    assert isinstance(stmt.target, ast.Name)
    py = stmt.target.id
    head = dotted(
        stmt.annotation.value if isinstance(stmt.annotation, ast.Subscript) else stmt.annotation
    ).split(".")[-1]
    if head == "ClassVar":
        return None
    ty, meta = mapper.map_meta(stmt.annotation, f"{struct}_{py}")
    if "impl Fn" in ty.rust():  # a stored callable needs a design decision (Box<dyn Fn>)
        marker = ctx.col.todo("PY2RS005", stmt, f"{struct}.{py}: a callable field", kind="type")
        ty = T(f"Py2rsUnmapped_Callable /* {marker} */")
    kw: dict[str, ast.expr] = {}
    for name in (
        n.id
        for n in ast.walk(stmt.annotation)
        if isinstance(n, ast.Name) and n.id in ctx.alias_meta
    ):
        meta = [*ctx.alias_meta[name], *meta]
        break
    unknown: list[str] = []
    for m in meta:
        call = _field_call(m) or _constraint_call(m)
        if call:
            kw.update({k.arg: k.value for k in call.keywords if k.arg})
            if _tail(call) in ANNOTATED_TYPES and call.args:
                kw[ANNOTATED_TYPES[_tail(call)]] = call.args[0]
        elif not (isinstance(m, ast.Constant) and isinstance(m.value, str)):
            unknown.append(ast.unparse(m))
    call = _field_call(stmt.value)
    if call:
        kw.update({k.arg: k.value for k in call.keywords if k.arg})
        if call.args and not (
            isinstance(call.args[0], ast.Constant) and call.args[0].value is Ellipsis
        ):
            kw.setdefault("default", call.args[0])
    default = kw.get("default") if (call or meta) else None
    if stmt.value is not None and not call:
        default = stmt.value
    factory = kw.get("default_factory")
    optional_by_absence = head == "NotRequired" or (kind == "typeddict" and not flags.total)
    attrs: list[ir.Arg] = []
    extra: list[ir.Item] = []
    default_expr: ir.RExpr | None = None
    is_none = isinstance(default, ast.Constant) and default.value is None
    if optional_by_absence or is_none:
        if ty.name != "Option":
            ctx.col.diag(
                "PY2RS009",
                stmt,
                f"{struct}.{py} becomes Option (default None / not required)",
                severity="info",
            )
        ty = option(ty)
        attrs.append(("default", None))
        if optional_by_absence or ctx.cfg.omit_none:  # Pydantic dumps None fields as null
            attrs.append(("skip_serializing_if", "Option::is_none"))
        default_expr = ir.Lit(kind="none", ty=ty)
    elif default is not None or factory is not None:
        serde_default, default_expr, extra = _default(ctx, mapper, struct, py, default, factory, ty)
        attrs.append(serde_default)
    docs: list[str] = []
    schema_attr: list[ir.Attribute] = []
    if isinstance(kw.get("description"), ast.Constant):
        docs.append(str(_const(kw["description"])))
    if ctx.cfg.schema_enabled:
        items, _ = field_items(ty, kw, default)
        if items:
            schema_attr.append(ir.Attribute(attr, items))
    if _const(kw.get("exclude")):
        attrs.append(("skip_serializing", None))
    rust = snake(py)
    if kind == "model":
        has_default = default is not None or factory is not None or optional_by_absence
        consts = {k: c.literal for k, c in ctx.consts.items() if c.literal is not None}
        plan = plan_field(
            ty, stmt.annotation, kw, unknown, flags, has_default, ctx.cfg.i64_models, consts
        )
        extra += _enforce(ctx, info, struct, py, rust, ty, stmt, plan, attrs)
    elif unknown or any(k in kw for k in NOT_ENFORCED_OUTSIDE_PYDANTIC):
        ctx.col.diag(
            "PY2RS017",
            stmt,
            f"{struct}.{py}: constraints are not enforced for a {kind}",
            construct=py,
        )
    _aliases(ctx, info, py, rust, kw, flags, attrs)
    info.fields[py] = FieldInfo(py, rust, ty, default_expr)
    serde = [ir.Attribute("serde", attrs)] if attrs else []
    return ir.FieldDef(
        rust, ty, docs, serde + schema_attr, span=ir.span_of(stmt, ctx.col.file)
    ), extra


NOT_ENFORCED_OUTSIDE_PYDANTIC = ("ge", "gt", "le", "lt", "min_length", "max_length", "pattern")


def _enforce(
    ctx: Ctx,
    info: ModelInfo,
    struct: str,
    py: str,
    rust: str,
    ty: RType,
    stmt: ast.AnnAssign,
    plan: FieldPlan,
    attrs: list[ir.Arg],
) -> list[ir.Item]:
    """Turn a field plan into `deserialize_with`, TODOs and drift entries."""
    items: list[ir.Item] = []
    problems = list(plan.problems)
    needs_runtime = plan.validator or plan.required_option
    if needs_runtime and ctx.cfg.vendor_runtime:
        problems.append("field validation needs the python2rust-rt feature pydantic (not vendored)")
        needs_runtime = False
    if needs_runtime:
        ctx.features.add("pydantic")
        if plan.validator:
            name = f"check_{wire_name(snake(struct))}_{wire_name(rust)}"
            attrs.append(("deserialize_with", name))
            items.append(ir.Validator(name, ty, plan.rules, span=ir.span_of(stmt, ctx.col.file)))
        else:
            attrs.append(("deserialize_with", "rt::pydantic::required"))
    for problem in problems:
        info.unchecked = True
        items.append(todo_item(ctx, "PY2RS017", stmt, f"{struct}.{py}: {problem}", "constraint"))
    info.inexact = info.inexact or bool(plan.drift)
    for code, text in plan.drift:
        ctx.col.diag(code, stmt, f"{struct}.{py}: {text}", severity="info", construct=py)
    info.validated = info.validated or plan.constrained
    return items


def _aliases(
    ctx: Ctx,
    info: ModelInfo,
    py: str,
    rust: str,
    kw: dict[str, ast.expr],
    flags: ModelFlags,
    attrs: list[ir.Arg],
) -> None:
    """Pydantic validates by alias but dumps by field name (unless `by_alias`, the FastAPI way)."""

    def text(key: str) -> str | None:
        value = _const(kw.get(key))
        return value if isinstance(value, str) else None

    alias = text("alias")
    read = text("validation_alias") or alias
    by_alias = ctx.cfg.profile == "fastapi"
    deserialize = read or py
    serialize = (text("serialization_alias") or alias or py) if by_alias else py
    plain = wire_name(rust)
    if deserialize == serialize:
        if deserialize != plain:
            attrs.insert(0, ("rename", deserialize))
    else:
        pair = tuple(
            (k, v)
            for k, v in (("deserialize", deserialize), ("serialize", serialize))
            if v != plain
        )
        attrs.insert(0, ("rename", pair))
    if read and read != py and flags.populate_by_name:
        attrs.insert(1, ("alias", py))
    info.aliased = info.aliased or any(a != py for a in (read, text("serialization_alias")) if a)


def _emptyish(node: ast.expr | None, ty: RType) -> bool:
    """A default equal to Rust's `Default::default()` for the field type."""
    if node is None or ty.name not in DEFAULT_TYPES:
        return False
    if isinstance(node, ast.Constant):
        return node.value is not None and not isinstance(node.value, bytes) and not node.value
    if isinstance(node, (ast.List, ast.Set, ast.Tuple)):
        return not node.elts
    return isinstance(node, ast.Dict) and not node.keys


def _default(
    ctx: Ctx,
    mapper: TypeMapper,
    struct: str,
    py: str,
    default: ast.expr | None,
    factory: ast.expr | None,
    ty: RType,
) -> tuple[ir.Arg, ir.RExpr, list[ir.Item]]:
    """(serde attribute arg, Rust default expression, helper items) for a field default."""
    std = ir.Call(func=ir.Path(path="Default::default"), ty=ty)
    if (
        factory is not None
        and isinstance(factory, ast.Name)
        and factory.id in FACTORIES
        and ty.name in DEFAULT_TYPES
    ):
        return ("default", None), std, []
    if _emptyish(default, ty):
        return ("default", None), std, []
    source: ast.expr | None = default
    if factory is not None:
        source = (
            factory.body
            if isinstance(factory, ast.Lambda)
            else ast.Call(func=factory, args=[], keywords=[])
        )
        ast.copy_location(source, factory)
        ast.fix_missing_locations(source)
    fn = f"default_{wire_name(snake(struct))}_{wire_name(snake(py))}"
    lw = CallLowerer(ctx, mapper)
    try:
        assert source is not None
        value = lw.coerce(lw.expr(source), ty)
    except Unsupported as exc:
        value = ir.TodoX(
            marker=ctx.col.todo(
                exc.code,
                exc.node or source,
                f"default of {struct}.{py}: {exc.construct}",
                kind="expr",
            )
        )
    helper = ir.Function(
        fn, [], ty, [ir.Return(value, True)], vis="pub ", span=ir.span_of(source, ctx.col.file)
    )
    ownership.apply(helper)
    return ("default", fn), ir.Call(func=ir.Path(path=fn), ty=ty), [helper]
