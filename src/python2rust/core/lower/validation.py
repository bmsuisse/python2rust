"""Pydantic behaviour of model fields: what the generated Rust enforces and what it cannot.

Enforced through a generated `deserialize_with` function (python2rust-rt feature `pydantic`): lax
coercion of int/float/bool (also inside Option and list), `ge/gt/le/lt/multiple_of`,
`min_length/max_length`, `pattern`, strip/lower/upper (field, `StringConstraints` or
`model_config`), and "required means present" for Optional fields without a default.

Everything else is never silently dropped: validators and unknown `Annotated` metadata, unknown
`Field`/`model_config` options and constraints on unsupported types become TODOs; differences that
cannot be a TODO (coercion for maps/sets/dates, integers beyond i64) are drift entries that keep
the model out of `models_clean`.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field, replace

from ..ir.rtypes import SHARED, RType
from ..ir.types import dotted

Rule = tuple[str, int | float | str | None]

NUMERIC_RULES = {"ge": "Ge", "gt": "Gt", "le": "Le", "lt": "Lt", "multiple_of": "MultipleOf"}
LENGTH_RULES = {
    "min_length": "MinLength",
    "max_length": "MaxLength",
    "min_items": "MinLength",
    "max_items": "MaxLength",
}
TRANSFORMS = {"strip_whitespace": "Strip", "to_lower": "Lower", "to_upper": "Upper"}
KNOWN_KWARGS = frozenset(NUMERIC_RULES) | frozenset(LENGTH_RULES) | frozenset(TRANSFORMS) | {
    "default", "default_factory", "alias", "validation_alias", "serialization_alias", "description",
    "title", "examples", "example", "deprecated", "json_schema_extra", "pattern", "strict", "exclude",
    "frozen", "repr", "init", "kw_only", "compare", "hash", "metadata", "validate_default",
    "allow_inf_nan",
}  # fmt: skip
SCALARS = ("i64", "f64", "bool", "String")
BENIGN_CONFIG = frozenset(
    {"from_attributes", "arbitrary_types_allowed", "title", "protected_namespaces",
     "defer_build", "use_attribute_docstrings", "json_schema_extra", "use_enum_values",
     "validate_by_alias", "env_file", "env_file_encoding", "env_prefix",
     "env_nested_delimiter", "case_sensitive", "env_ignore_empty", "secrets_dir",
     "cli_parse_args"}
)  # fmt: skip
CONFIG_TRANSFORMS = {
    "str_strip_whitespace": "strip_whitespace",
    "str_to_lower": "to_lower",
    "str_to_upper": "to_upper",
}
CONFIG_LENGTHS = {"str_min_length": "min_length", "str_max_length": "max_length"}


def enforceable_meta(node: ast.expr) -> bool:
    """`Annotated[...]` metadata whose effect the field planner knows (or that has none)."""
    if isinstance(node, ast.Constant):
        return True
    name = dotted(node.func if isinstance(node, ast.Call) else node).split(".")[-1]
    return name in (
        "Field",
        "StringConstraints",
        "Ge",
        "Gt",
        "Le",
        "Lt",
        "MinLen",
        "MaxLen",
        "MultipleOf",
    )


@dataclass
class ModelFlags:
    forbid: bool = False
    populate_by_name: bool = False
    total: bool = True
    strict: bool = False
    frozen: bool = False  # assignment to a field raises in Python
    str_rules: dict[str, ast.expr] = field(default_factory=dict)  # applied to every str field
    problems: list[str] = field(default_factory=list)  # model_config options not translated


def _literal(
    node: ast.expr | None, consts: dict[str, int | float | str | bool] | None = None
) -> object:
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        inner = _literal(node.operand, consts)
        return -inner if isinstance(inner, int | float) and not isinstance(inner, bool) else None
    if isinstance(node, ast.Constant):
        return node.value
    if consts and isinstance(node, ast.Name) and node.id in consts:
        return consts[node.id]
    return None


def _config_items(value: ast.expr) -> list[tuple[str, ast.expr]] | None:
    if isinstance(value, ast.Call):
        return [(k.arg, k.value) for k in value.keywords if k.arg] if not value.args else None
    if isinstance(value, ast.Dict):
        keys = [_literal(k) for k in value.keys]
        if all(isinstance(k, str) for k in keys):
            return [(str(k), v) for k, v in zip(keys, value.values, strict=True)]
    return None


def read_config(node: ast.ClassDef, parent: ModelFlags | None) -> ModelFlags:
    """`model_config` (and `total=False`) of a class, starting from the parent model's settings."""
    flags = replace(parent) if parent else ModelFlags()
    flags.str_rules, flags.problems = dict(flags.str_rules), []
    flags.total = not any(k.arg == "total" and _literal(k.value) is False for k in node.keywords)
    for stmt in node.body:
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [getattr(stmt, "target", None)]
        if not any(isinstance(t, ast.Name) and t.id == "model_config" for t in targets):
            continue
        value = getattr(stmt, "value", None)
        items = _config_items(value) if value is not None else None
        if items is None:
            flags.problems.append("a computed model_config")
            continue
        for key, value in items:
            _config_key(flags, key, value)
    return flags


def _config_key(flags: ModelFlags, key: str, value: ast.expr) -> None:
    literal = _literal(value)
    if key == "extra":
        flags.forbid = literal == "forbid"
        if literal not in ("forbid", "ignore"):
            flags.problems.append(f"model_config extra={ast.unparse(value)}")
    elif key in ("populate_by_name", "validate_by_name"):
        flags.populate_by_name = bool(literal)
    elif key == "strict":
        flags.strict = bool(literal)
    elif key == "frozen":
        flags.frozen = bool(literal)
    elif key in CONFIG_TRANSFORMS:
        flags.str_rules[CONFIG_TRANSFORMS[key]] = value
    elif key in CONFIG_LENGTHS:
        flags.str_rules[CONFIG_LENGTHS[key]] = value
    elif key not in BENIGN_CONFIG:
        flags.problems.append(f"model_config {key}")


@dataclass
class FieldPlan:
    rules: list[Rule] = field(default_factory=list)
    validator: bool = False  # needs a generated deserialize_with function
    required_option: bool = False
    problems: list[str] = field(default_factory=list)  # cannot be enforced: TODO
    drift: list[tuple[str, str]] = field(default_factory=list)  # (code, text): not-clean
    constrained: bool = False  # constructing the model must validate too


def _deshare(ty: RType) -> RType:
    """The value type of a field: the `Shared` handle around lists, dicts and models is not part of
    what the validation rules talk about."""
    while ty.name == SHARED:
        ty = ty.args[0]
    return RType(ty.name, tuple(_deshare(a) for a in ty.args))


def _base(ty: RType) -> RType:
    while ty.name in ("Option", "Vec") and ty.args:
        ty = ty.args[0]
    return ty


def _supported(ty: RType) -> bool:
    return _base(ty).name in SCALARS


def _mentions(ty: RType, names: tuple[str, ...]) -> bool:
    return ty.name in names or any(_mentions(a, names) for a in ty.args)


def _bounds(
    plan: FieldPlan,
    ty: RType,
    kw: dict[str, ast.expr],
    consts: dict[str, int | float | str | bool] | None = None,
) -> None:
    inner = ty.args[0] if ty.name == "Option" else ty
    for key, value in kw.items():
        if key not in KNOWN_KWARGS:
            plan.problems.append(f"Field option {key}")
            continue
        literal = _literal(value, consts)
        if key == "allow_inf_nan":
            if literal is True:
                plan.problems.append("Field option allow_inf_nan=True (JSON forbids NaN/Inf)")
            continue
        if key in TRANSFORMS:
            if literal and inner.name == "String":
                plan.rules.append((TRANSFORMS[key], None))
            elif literal:
                plan.problems.append(f"{key} on {ty.rust()}")
            continue
        if isinstance(value, ast.Constant) and value.value is None:
            continue
        if key in NUMERIC_RULES:
            if inner.name in ("i64", "f64") and isinstance(literal, int | float):
                plan.rules.append((NUMERIC_RULES[key], float(literal)))
            else:
                plan.problems.append(f"{key} on {ty.rust()}")
        elif key in LENGTH_RULES:
            if inner.name in ("String", "Vec") and isinstance(literal, int):
                plan.rules.append((LENGTH_RULES[key], literal))
            else:
                plan.problems.append(f"{key} on {ty.rust()}")
        elif key == "pattern":
            if inner.name == "String" and isinstance(literal, str):
                plan.rules.append(("Pattern", literal))
            else:
                plan.problems.append(f"pattern on {ty.rust()}")


def _order(rules: list[Rule]) -> list[Rule]:
    """Pydantic transforms the string before it checks lengths and patterns."""
    return sorted(rules, key=lambda r: r[0] not in ("Strip", "Lower", "Upper"))


def plan_field(
    ty: RType,
    annotation: ast.expr,
    kw: dict[str, ast.expr],
    unknown_meta: list[str],
    flags: ModelFlags,
    has_default: bool,
    bigint_ok: bool,
    consts: dict[str, int | float | str | bool] | None = None,
) -> FieldPlan:
    """What Pydantic does for one field of a BaseModel, and how much of it Rust will do."""
    ty = _deshare(ty)
    plan = FieldPlan()
    plan.problems += [f"annotation metadata {m}" for m in unknown_meta]
    inner = ty.args[0] if ty.name == "Option" else ty
    if inner.name == "String":
        kw = {**flags.str_rules, **kw}
    _bounds(plan, ty, kw, consts)
    plan.constrained = bool(plan.rules)
    strict = flags.strict or _literal(kw.get("strict"), consts) is True
    names = {
        dotted(n).split(".")[-1]
        for n in ast.walk(annotation)
        if isinstance(n, ast.Name | ast.Attribute)
    }
    if "Literal" in names and not _mentions(ty, ("String",)) and _mentions(ty, ("i64", "bool")):
        plan.problems.append("a Literal of ints/bools (values are not restricted)")
    coercible = _mentions(ty, ("i64", "f64", "bool"))
    if strict and plan.rules and coercible:
        plan.problems.append("constraints on a strict field")
    elif coercible and not strict and _supported(ty) and "Literal" not in names:
        plan.validator = True
    elif coercible and not strict:
        plan.drift.append(("PY2RS043", "Pydantic coerces values inside this type; Rust is strict"))
    if "Decimal" in names or _mentions(ty, ("chrono::DateTime<chrono::Utc>", "chrono::NaiveDate")):
        plan.drift.append(("PY2RS043", "accepted input formats differ for dates/times/Decimal"))
    if {"int", "float"} <= names and ty.name != "Vec" and _mentions(ty, ("f64",)):
        plan.drift.append(("PY2RS043", "int | float is f64: integers are written back as floats"))
    if _mentions(ty, ("i64", "serde_json::Value")) and not bigint_ok:
        kinds = {r[0] for r in plan.rules}
        bounded = bool(kinds & {"Ge", "Gt"}) and bool(kinds & {"Le", "Lt"})
        if not bounded or _mentions(ty, ("serde_json::Value",)):
            plan.drift.append(
                ("PY2RS056", "integers beyond i64 are accepted by Pydantic, not by Rust")
            )
    plan.required_option = ty.name == "Option" and not has_default
    plan.validator = plan.validator or (plan.constrained and _supported(ty))
    if plan.constrained and not _supported(ty):
        plan.problems.append(f"constraints on {ty.rust()}")
    plan.rules = _order(plan.rules)
    return plan
