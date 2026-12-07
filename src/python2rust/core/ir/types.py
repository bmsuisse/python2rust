"""Python annotation -> Rust type. Generated enums (Literal, Union) are collected on the mapper."""

from __future__ import annotations

import ast
from collections.abc import Callable

from ..frontend.names import camel, variant_name
from ..lower.context import Ctx, ModelInfo
from . import nodes as ir
from .rtypes import (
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
    option,
)

SIMPLE = {
    "str": STR,
    "LiteralString": STR,
    "int": INT,
    "float": FLOAT,
    "bool": BOOL,
    "bytes": BYTES,
    "None": UNIT,
}
LISTS = {
    "list",
    "List",
    "Sequence",
    "MutableSequence",
    "Iterable",
    "Collection",
    "deque",
    "Iterator",
}
DICTS = {"dict", "Dict", "Mapping", "MutableMapping", "OrderedDict", "defaultdict"}
SETS = {"set", "Set", "frozenset", "FrozenSet", "AbstractSet", "MutableSet"}
ANYS = {"Any", "object", "JsonValue", "JSON"}
WRAPPERS = {
    "Final",
    "ClassVar",
    "Required",
    "NotRequired",
    "ReadOnly",
    "InitVar",
    "Mapped",
    "AbstractContextManager",
    "AbstractAsyncContextManager",
    "ContextManager",
    "AsyncContextManager",
}
ENUM_DERIVES = ["Debug", "Clone", "Copy", "PartialEq", "Eq", "Hash", "Serialize", "Deserialize"]


def dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{dotted(node.value)}.{node.attr}"
    return ""


class TypeMapper:
    def __init__(self, ctx: Ctx) -> None:
        self.ctx = ctx
        self.generated: list[ir.Item] = []
        self._enum_names: dict[tuple[str, ...], str] = {}
        self._used: set[str] = set()

    # -- public ---------------------------------------------------------------------------
    def map(self, node: ast.expr | None, hint: str = "Kind") -> RType:
        return self.map_meta(node, hint)[0]

    def map_meta(self, node: ast.expr | None, hint: str = "Kind") -> tuple[RType, list[ast.expr]]:
        """Map an annotation; also return `Annotated[...]` metadata expressions."""
        if node is None:
            return UNKNOWN, []
        if isinstance(node, ast.Subscript) and dotted(node.value).split(".")[-1] == "Annotated":
            items = _elements(node.slice)
            return self.map(items[0], hint), items[1:]
        return self._map(node, hint), []

    def _register(self, name: str) -> None:
        if self.ctx.cfg.schema_enabled:
            self.ctx.schemas.append(name)

    def flush(self) -> list[ir.Item]:
        items, self.generated = self.generated, []
        return items

    # -- dispatch -------------------------------------------------------------------------
    def _map(self, node: ast.expr, hint: str) -> RType:
        if isinstance(node, ast.Constant):
            if node.value is None:
                return UNIT
            if isinstance(node.value, str):
                return self._forward(node, hint)
            return self._unknown(node)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            return self._union(_flatten_or(node), node, hint)
        if isinstance(node, ast.Subscript):
            return self._subscript(node, hint)
        if isinstance(node, (ast.Name, ast.Attribute)):
            return self._named(node, hint)
        return self._unknown(node)

    def shared(self, ty: RType) -> RType:
        """A Python list/dict/set/instance is a handle (`Shared<T>`), unless shared = "off"."""
        return T(SHARED, ty) if self.ctx.cfg.shared != "off" else ty

    def shared_model(self, info: ModelInfo) -> RType:
        ty = T(info.rust)
        return ty if info.frozen else self.shared(ty)

    def _forward(self, node: ast.Constant, hint: str) -> RType:
        try:
            inner = ast.parse(str(node.value), mode="eval").body
        except SyntaxError:
            return self._unknown(node)
        ast.copy_location(inner, node)
        for child in ast.walk(inner):
            ast.copy_location(child, node)
        return self._map(inner, hint)

    def _named(self, node: ast.Name | ast.Attribute, hint: str) -> RType:
        name = dotted(node)
        last = name.split(".")[-1]
        cfg = self.ctx.cfg.type_map
        resolved = self.ctx.resolve(name)
        for key in (name, resolved, last):
            if key in cfg:
                if last == "Decimal" and cfg[key] == "String":
                    self.ctx.col.diag(
                        "PY2RS009", node, "Decimal is kept as a String (JSON form)", severity="info"
                    )
                return T(cfg[key])
        if last in self.ctx.aliases and "." not in name:
            return self.ctx.aliases[last]
        if last in SIMPLE and "." not in name:
            return SIMPLE[last]
        if last in ANYS:
            self.ctx.col.diag(
                "PY2RS007", node, f"{last} maps to serde_json::Value", severity="info"
            )
            return VALUE
        if last in LISTS | SETS | DICTS | {"tuple", "Tuple"}:
            return self._subscript_args(last, [], node, hint)
        member = self.ctx.project_member(name) if "." in name else None
        if member and member[0].kind == "alias":
            return member[0].obj
        if member and member[0].kind in ("model", "enum"):
            from ..frontend.project_imports import bring_in

            bring_in(self.ctx, member[0], member[0].name)
            obj = member[0].obj
            return self.shared_model(obj) if member[0].kind == "model" else T(obj.rust)
        if name in self.ctx.models:
            return self.shared_model(self.ctx.models[name])
        if name in self.ctx.traits:
            return self.ctx.trait_obj_ty(self.ctx.traits[name].rust)
        if name in self.ctx.enums:
            return T(self.ctx.enums[name].rust)
        if name in self.ctx.opaque:
            return T(name)
        return self._unknown(node)

    def _subscript(self, node: ast.Subscript, hint: str) -> RType:
        head = dotted(node.value).split(".")[-1]
        return self._subscript_args(head, _elements(node.slice), node, hint)

    def _subscript_args(self, head: str, args: list[ast.expr], node: ast.expr, hint: str) -> RType:
        sub: Callable[[ast.expr], RType] = lambda a: self.map(a, hint)  # noqa: E731
        if head == "Optional" and args:
            return option(sub(args[0]))
        if head == "Union":
            return self._union(args, node, hint)
        if head == "Literal":
            return self._literal(args, node, hint)
        if head in ("Task", "Future") and args:
            return T("tokio::task::JoinHandle", sub(args[0]))
        if head in WRAPPERS and args:
            return sub(args[0])
        if head in LISTS:
            return self.shared(T("Vec", sub(args[0]) if args else self._any(node)))
        if head in SETS:
            return self.shared(T(SET, sub(args[0]) if args else self._any(node)))
        if head in DICTS:
            if len(args) == 2:
                return self.shared(T(MAP, sub(args[0]), sub(args[1])))
            return self.shared(T(MAP, STR, self._any(node)))
        if head in ("tuple", "Tuple"):
            return self._tuple(args, node, hint)
        if head == "Callable" and len(args) == 2 and isinstance(args[0], ast.List):
            inputs = ", ".join(self.map(a, hint).rust() for a in args[0].elts)
            output = self.map(args[1], hint)
            arrow = "" if output == UNIT else f" -> {output.rust()}"
            return T(f"impl Fn({inputs}){arrow}")
        return self._unknown(node)

    def _tuple(self, args: list[ast.expr], node: ast.expr, hint: str) -> RType:
        if not args:
            return T("Vec", self._any(node))
        if len(args) == 2 and isinstance(args[1], ast.Constant) and args[1].value is Ellipsis:
            return T("Vec", self.map(args[0], hint))
        if len(args) == 1 and isinstance(args[0], ast.Tuple) and not args[0].elts:
            return UNIT
        return T("tuple", *(self.map(a, hint) for a in args))

    def _any(self, node: ast.AST) -> RType:
        self.ctx.col.diag(
            "PY2RS007", node, "unparameterised container: Value elements", severity="info"
        )
        return VALUE

    def _unknown(self, node: ast.AST) -> RType:
        text = ast.unparse(node)
        marker = self.ctx.col.todo("PY2RS005", node, f"type {text}", kind="type")
        ident = "".join(c if c.isalnum() else "_" for c in text)
        return T(f"Py2rsUnmapped_{ident} /* {marker} */")

    # -- Literal and Union -> enums -------------------------------------------------------
    def _literal(self, args: list[ast.expr], node: ast.expr, hint: str) -> RType:
        values = [a.value for a in args if isinstance(a, ast.Constant)]
        if len(values) != len(args) or not values:
            return self._unknown(node)
        kinds = {type(v) for v in values}
        if kinds == {str}:
            return self._string_enum([str(v) for v in values], hint)
        if kinds <= {int, bool} and len(kinds) == 1:
            self.ctx.col.diag(
                "PY2RS009", node, "Literal of ints/bools maps to its base type", severity="info"
            )
            return BOOL if kinds == {bool} else INT
        return self._unknown(node)

    def _string_enum(self, values: list[str], hint: str) -> RType:
        key = tuple(values)
        if key not in self._enum_names:
            name = self._fresh(camel(hint) or "Kind")
            taken: set[str] = set()
            variants = []
            table: dict[object, str] = {}
            for i, value in enumerate(values):
                vname = variant_name(value, i, taken)
                table[value] = vname
                attrs = [ir.Attribute("serde", [("rename", value)])] if vname != value else []
                variants.append(ir.Variant(vname, attrs=attrs))
            self.ctx.lit_enums[name] = table
            self._enum_names[key] = name
            self.generated.append(ir.EnumDef(name, variants, self.ctx.derives(*ENUM_DERIVES)))
            self._register(name)
        return T(self._enum_names[key])

    def _fresh(self, base: str) -> str:
        name, n = base, 1
        while name in self._used or name in {m.rust for m in self.ctx.models.values()}:
            n += 1
            name = f"{base}{n}"
        self._used.add(name)
        return name

    def _union(self, members: list[ast.expr], node: ast.expr, hint: str) -> RType:
        non_none = [m for m in members if not (isinstance(m, ast.Constant) and m.value is None)]
        has_none = len(non_none) != len(members)
        mapped = [self.map(m, hint) for m in non_none]
        unique = list(dict.fromkeys(mapped))
        if len(unique) == 1:
            result = unique[0]
        elif set(unique) == {INT, FLOAT}:
            self.ctx.col.diag("PY2RS009", node, "int | float maps to f64", severity="info")
            result = FLOAT
        else:
            result = self._union_enum(unique, node)
        return option(result) if has_none else result

    def _union_enum(self, types: list[RType], node: ast.AST) -> RType:
        names = [_union_variant(t) for t in types]
        enum_name = "Or".join(dict.fromkeys(names))
        if enum_name not in self._used:
            self._used.add(enum_name)
            taken: set[str] = set()
            variants = []
            for name, ty in zip(names, types, strict=False):
                vname = name
                while vname in taken:
                    vname += "2"
                taken.add(vname)
                variants.append(ir.Variant(vname, payload=ty))
            self.ctx.unions[enum_name] = [
                (v.name, t) for v, t in zip(variants, types, strict=False)
            ]
            derives = self.ctx.derives("Debug", "Clone", "PartialEq", "Serialize", "Deserialize")
            self.generated.append(
                ir.EnumDef(
                    enum_name,
                    variants,
                    derives,
                    attrs=[ir.Attribute("serde", [("untagged", None)])],
                )
            )
            self._register(enum_name)
            self.ctx.col.diag(
                "PY2RS008", node, f"union -> untagged enum {enum_name}", severity="info"
            )
        return T(enum_name)


def _union_variant(ty: RType) -> str:
    if ty.name == "String":
        return "Str"
    if ty.name == "i64":
        return "Int"
    if ty.name == "f64":
        return "Float"
    if ty.name == "bool":
        return "Bool"
    if ty.name == "Vec":
        return "List" + (_union_variant(arg(ty)) if ty.args and arg(ty).known else "")
    if ty.name == MAP:
        return "Dict"
    if ty.name == "Option":
        return "Opt" + _union_variant(arg(ty))
    clean = "".join(c for c in ty.name if c.isalnum())
    return camel(clean) or "Other"


def _elements(slice_node: ast.expr) -> list[ast.expr]:
    return list(slice_node.elts) if isinstance(slice_node, ast.Tuple) else [slice_node]


def _flatten_or(node: ast.expr) -> list[ast.expr]:
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _flatten_or(node.left) + _flatten_or(node.right)
    return [node]


def _esc(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')
