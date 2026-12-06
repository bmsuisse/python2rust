"""Plain classes and class methods -> Rust structs + `impl` blocks.

Handles:
- Plain Python classes (`class Foo:` with `__init__` and/or typed class attributes) -> `pub struct` + `impl Foo`
- Instance methods (`&self` / `&mut self`), `async` methods, `@staticmethod`, `@property`,
  `__len__` (`len` + `is_empty`), `__str__` (`to_str`), `__repr__` (`to_repr`) on plain classes,
  `@dataclass`es, and Pydantic `BaseModel`s.
- Unsupported class features (unknown bases, metaclasses, unannotated `__init__` params,
  untyped `self.x = ...` attributes, unsupported dunders, validators) fall back cleanly to
  explicit `PY2RS013`/`PY2RS018` TODOs.
"""

from __future__ import annotations

import ast
import copy
import re
from dataclasses import dataclass, field

from ..frontend.names import camel, const_name, fn_name, snake
from ..ir import nodes as ir
from ..ir.rtypes import BOOL, FLOAT, INT, STR, UNIT, RType, T, peel
from ..ir.types import TypeMapper, dotted
from ..passes import ownership
from ..passes.analysis import Analysis, analyze
from .calls import CallLowerer
from .context import Ctx, FieldInfo, FuncSig, MethodInfo, ModelInfo, ParamSig
from .funcs import (
    MUTABLE_DEFAULTS,
    Func,
    _body_devirt,
    _is_generator,
    _returns_value,
    build_sig,
    convention,
    docstring,
    review_reason,
    todo_item,
)
from .lowerer import NotFresh, Unsupported, Var, local_name
from .stmts import StmtLowerer

ALLOWED_METHOD_DECORATORS = frozenset({"staticmethod", "property", "classmethod"})
SUPPORTED_DUNDERS = frozenset({"__init__", "__len__", "__str__", "__repr__"})
VALIDATOR_DECORATORS = frozenset(
    {"field_validator", "model_validator", "validator", "root_validator", "computed_field"}
)
DUNDER_RUST_NAMES = {"__len__": "len", "__str__": "to_str", "__repr__": "to_repr"}


@dataclass
class DeferredMethod:
    node: Func
    cls_name: str
    info: ModelInfo
    kind: str  # "init" | "method" | "static" | "property" | "len" | "str" | "repr"
    sig: FuncSig
    ana: Analysis
    self_name: str | None
    method_info: MethodInfo | None
    todos_sig: int = 0


@dataclass
class DeferredImpl:
    cls_name: str
    info: ModelInfo
    methods: list[DeferredMethod] = field(default_factory=list)
    consts: list[ir.Const] = field(default_factory=list)
    class_node: ast.ClassDef | None = None
    has_struct_todos: bool = False


def _tail(node: ast.expr) -> str:
    return dotted(node.func if isinstance(node, ast.Call) else node).split(".")[-1]


def _bases(node: ast.ClassDef) -> list[str]:
    return [dotted(b).split(".")[-1] for b in node.bases]


def _is_generic(node: ast.ClassDef) -> bool:
    return bool(getattr(node, "type_params", None)) or any(
        dotted(b.value if isinstance(b, ast.Subscript) else b).split(".")[-1] == "Generic"
        for b in node.bases
    )


def _find_init(node: ast.ClassDef) -> ast.FunctionDef | None:
    for s in node.body:
        if isinstance(s, ast.FunctionDef) and s.name == "__init__":
            return s
    return None


def can_register_plain(ctx: Ctx, node: ast.ClassDef) -> bool:
    """Fast syntactic check during pre-pass: could this plain class become a Rust struct?"""
    if node.keywords or _is_generic(node):
        return False
    bases = _bases(node)
    if any(
        b != "object"
        and b not in ctx.traits
        and not (b in ctx.models and ctx.models[b].source == "class")
        for b in bases
    ):
        return False
    has_ann = any(
        isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Name) for s in node.body
    )
    has_methods = any(isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)) for s in node.body)
    has_parent = any(b != "object" for b in bases)
    if not has_ann and not has_methods and not has_parent:
        return False
    if any(isinstance(s, ast.AsyncFunctionDef) and s.name == "__init__" for s in node.body):
        return False
    init = _find_init(node)
    if init is not None:
        if init.decorator_list:
            return False
        a = init.args
        positional = a.posonlyargs + a.args
        if not positional:
            return False
        if a.vararg is not None or a.kwarg is not None:
            return False
        if any(p.annotation is None for p in [*positional[1:], *a.kwonlyargs]):
            return False
    return True


def register_plain(ctx: Ctx, node: ast.ClassDef) -> bool:
    if not can_register_plain(ctx, node):
        return False
    ctx.models[node.name] = ModelInfo(camel(node.name), source="class")
    return True


def _build_method_sig(
    ctx: Ctx,
    mapper: TypeMapper,
    node: Func,
    ana: Analysis,
    *,
    strip_self: bool,
    rust_override: str | None = None,
    ret_override: RType | None = None,
) -> tuple[FuncSig, str | None]:
    """Build a FuncSig for a method (stripping `self` when `strip_self=True`)."""
    a = node.args
    positional = a.posonlyargs + a.args
    self_name: str | None = None
    if strip_self:
        if not positional:
            raise Unsupported("PY2RS013", f"method {node.name} missing self parameter", node)
        self_name = positional[0].arg
        positional = positional[1:]
    defaults: list[ast.expr | None] = [None] * (len(positional) - len(a.defaults)) + list(
        a.defaults
    )
    entries = [(p, d, "pos") for p, d in zip(positional, defaults, strict=False)]
    entries += [(p, d, "kwonly") for p, d in zip(a.kwonlyargs, a.kw_defaults, strict=False)]
    missing = [p.arg for p, _, _ in entries if p.annotation is None]
    missing += [v.arg for v in (a.vararg, a.kwarg) if v is not None and v.annotation is None]
    if missing or (ret_override is None and node.returns is None and _returns_value(node)):
        what = f"parameter {missing[0]}" if missing else "return type"
        raise Unsupported("PY2RS006", f"missing annotation for {what} of {node.name}()", node)
    params: list[ParamSig] = []
    for p, default, kind in entries:
        ty = mapper.map(p.annotation, f"{node.name}_{p.arg}")
        conv = convention(ctx, p.arg, ty, ana)
        params.append(
            ParamSig(
                p.arg, local_name(p.arg), ty, conv, default, kind, p.arg in ana.mutated and not conv
            )
        )
        if isinstance(default, MUTABLE_DEFAULTS):
            if p.arg in ana.method_mut or p.arg in ana.attr_mut:
                raise Unsupported(
                    "PY2RS033", f"mutable default {p.arg} is shared across calls and mutated", p
                )
            ctx.col.diag(
                "PY2RS033",
                p,
                f"mutable default for {p.arg} is never mutated",
                severity="info",
                construct=p.arg,
            )
    for var, kind in ((a.vararg, "vararg"), (a.kwarg, "kwarg")):
        if var is None:
            continue
        inner = mapper.map(var.annotation, f"{node.name}_{var.arg}")
        ty = T("Vec", inner) if kind == "vararg" else T("IndexMap", STR, inner)
        params.append(ParamSig(var.arg, local_name(var.arg), ty, "", None, kind))
        ctx.col.diag(
            "PY2RS015",
            var,
            f"{'*' if kind == 'vararg' else '**'}{var.arg} became {ty.rust()}",
            construct=var.arg,
        )
    if any(d is not None for _, d, _ in entries):
        ctx.col.diag(
            "PY2RS016",
            node,
            f"{node.name}() has default arguments",
            severity="info",
            construct=node.name,
        )
    if ret_override is not None:
        ret = ret_override
    elif node.returns is not None:
        ret = mapper.map(node.returns, f"{node.name}_result")
    else:
        ret = UNIT
    rust_name = rust_override or fn_name(node.name)
    return (
        FuncSig(node.name, rust_name, params, ret, is_async=isinstance(node, ast.AsyncFunctionDef)),
        self_name,
    )


def _expand_tuple_self_assigns(stmts: list[ast.stmt], self_name: str) -> list[ast.stmt]:
    """Desugar `self.a, self.b = x, y` into separate `self.a = x; self.b = y` assignments."""
    out: list[ast.stmt] = []
    for s in stmts:
        if (
            isinstance(s, ast.Assign)
            and len(s.targets) == 1
            and isinstance(s.targets[0], ast.Tuple)
            and isinstance(s.value, ast.Tuple)
            and len(s.targets[0].elts) == len(s.value.elts)
            and all(
                isinstance(t, ast.Attribute)
                and isinstance(t.value, ast.Name)
                and t.value.id == self_name
                for t in s.targets[0].elts
            )
        ):
            for t, v in zip(s.targets[0].elts, s.value.elts, strict=True):
                a = ast.Assign(targets=[t], value=v)
                ast.copy_location(a, s)
                out.append(a)
        else:
            out.append(s)
    return out


class _SubstNames(ast.NodeTransformer):
    def __init__(self, mapping: dict[str, ast.expr]) -> None:
        self.mapping = mapping

    def visit_Name(self, node: ast.Name) -> ast.AST:
        if isinstance(node.ctx, ast.Load) and node.id in self.mapping:
            return copy.deepcopy(self.mapping[node.id])
        return node


def _expand_super_init(
    stmts: list[ast.stmt],
    self_name: str,
    parent_init: ast.FunctionDef | None,
) -> list[ast.stmt]:
    """Inline `super().__init__(args...)` using the parent class/ABC `__init__` body."""
    if parent_init is None:
        return stmts
    out: list[ast.stmt] = []
    p_pos = parent_init.args.posonlyargs + parent_init.args.args
    p_self = p_pos[0].arg if p_pos else "self"
    p_params = [a.arg for a in p_pos[1:]]
    p_defaults = list(parent_init.args.defaults)
    default_map = dict(zip(reversed(p_params), reversed(p_defaults), strict=False))
    _, p_body = docstring(parent_init.body)
    for s in stmts:
        if (
            isinstance(s, ast.Expr)
            and isinstance(s.value, ast.Call)
            and isinstance(s.value.func, ast.Attribute)
            and s.value.func.attr == "__init__"
            and isinstance(s.value.func.value, ast.Call)
            and isinstance(s.value.func.value.func, ast.Name)
            and s.value.func.value.func.id == "super"
        ):
            call = s.value
            mapping: dict[str, ast.expr] = {p_self: ast.Name(id=self_name, ctx=ast.Load())}
            for pname, arg_expr in zip(p_params, call.args, strict=False):
                mapping[pname] = arg_expr
            for kw in call.keywords:
                if kw.arg:
                    mapping[kw.arg] = kw.value
            for pname, dval in default_map.items():
                mapping.setdefault(pname, dval)
            for ps in p_body:
                sub = _SubstNames(mapping).visit(copy.deepcopy(ps))
                assert isinstance(sub, ast.stmt)
                ast.fix_missing_locations(sub)
                out.append(sub)
        else:
            out.append(s)
    return out


def _class_const(ctx: Ctx, stmt: ast.Assign) -> tuple[str, str, RType, ir.Const] | None:
    """Turn a literal class attribute `PI = 3.14` into `pub const PI: f64 = 3.14;`."""
    if len(stmt.targets) != 1 or not isinstance(stmt.targets[0], ast.Name):
        return None
    py = stmt.targets[0].id
    val = stmt.value
    neg = False
    if isinstance(val, ast.UnaryOp) and isinstance(val.op, ast.USub):
        neg = True
        val = val.operand
    if not isinstance(val, ast.Constant):
        return None
    v = val.value
    rname = const_name(py)
    span = ir.span_of(stmt, ctx.col.file)
    if isinstance(v, bool) and not neg:
        return (
            py,
            rname,
            BOOL,
            ir.Const(rname, BOOL, ir.lit("bool", v, BOOL), "const", "pub ", span=span),
        )
    if isinstance(v, int) and not isinstance(v, bool):
        n = -v if neg else v
        return (
            py,
            rname,
            INT,
            ir.Const(rname, INT, ir.lit("int", n, INT), "const", "pub ", span=span),
        )
    if isinstance(v, float):
        x = -v if neg else v
        return (
            py,
            rname,
            FLOAT,
            ir.Const(rname, FLOAT, ir.lit("float", x, FLOAT), "const", "pub ", span=span),
        )
    if isinstance(v, str) and not neg:
        return (
            py,
            rname,
            STR,
            ir.Const(rname, T("&", T("str")), ir.lit("str", v, STR), "const", "pub ", span=span),
        )
    return None


def _walk_self_attrs(
    stmts: list[ast.stmt], self_name: str
) -> list[tuple[str, ast.expr | None, ast.expr | None, ast.stmt]]:
    """Find `self.<attr> = expr` and `self.<attr>: T = expr` assignments in `__init__`."""
    found: list[tuple[str, ast.expr | None, ast.expr | None, ast.stmt]] = []

    def visit(body: list[ast.stmt]) -> None:
        for s in body:
            if isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Attribute):
                if isinstance(s.target.value, ast.Name) and s.target.value.id == self_name:
                    found.append((s.target.attr, s.annotation, s.value, s))
            elif isinstance(s, ast.Assign):
                for t in s.targets:
                    if (
                        isinstance(t, ast.Attribute)
                        and isinstance(t.value, ast.Name)
                        and t.value.id == self_name
                    ):
                        found.append((t.attr, None, s.value, s))
            elif isinstance(s, (ast.If, ast.For, ast.While)):
                visit(s.body)
                visit(s.orelse)
            elif isinstance(s, (ast.With,)):
                visit(s.body)
            elif isinstance(s, ast.Try):
                visit(s.body)
                for h in s.handlers:
                    visit(h.body)
                visit(s.orelse)
                visit(s.finalbody)

    visit(stmts)
    return found


def _parent_init_node(ctx: Ctx, bases: list[str]) -> ast.FunctionDef | None:
    for b in bases:
        if b in ctx.models and ctx.models[b].init_node is not None:
            return ctx.models[b].init_node
        if b in ctx.traits and ctx.traits[b].init_node is not None:
            return ctx.traits[b].init_node
    return None


def lower_plain_class(
    ctx: Ctx, mapper: TypeMapper, node: ast.ClassDef
) -> tuple[list[ir.Item], DeferredImpl | None]:
    """Lower a plain class into a Rust struct + DeferredImpl, or fall back to PY2RS013."""
    if not can_register_plain(ctx, node):
        ctx.models.pop(node.name, None)
        return [todo_item(ctx, "PY2RS013", node, f"class {node.name}", "class")], None

    snap = ctx.col.snapshot()
    info = ctx.models.get(node.name)
    if info is None:
        info = ModelInfo(camel(node.name), source="class")
        ctx.models[node.name] = info
    info.fields.clear()
    info.ir_fields.clear()
    info.methods.clear()
    info.consts.clear()
    info.traits.clear()
    info.init_sig = None
    info.init_node = None
    info.method_nodes.clear()

    fields: list[ir.FieldDef] = []
    extra: list[ir.Item] = []
    consts: list[ir.Const] = []

    bases = _bases(node)
    parent_models = [
        ctx.models[b] for b in bases if b in ctx.models and ctx.models[b].source == "class"
    ]
    parent_traits = [b for b in bases if b in ctx.traits]
    info.traits = list(parent_traits)

    # 0. Inherit fields from parent plain classes and stateful ABCs.
    for pm in parent_models:
        for py, fi in pm.fields.items():
            if py not in info.fields:
                info.fields[py] = fi
                fields.append(ir.FieldDef(fi.rust, fi.ty, [], []))
        info.consts.update(pm.consts)
        for pt in pm.traits:
            if pt not in info.traits:
                info.traits.append(pt)
    for pt in parent_traits:
        for py, fi in ctx.traits[pt].init_fields.items():
            if py not in info.fields:
                info.fields[py] = fi
                fields.append(ir.FieldDef(fi.rust, fi.ty, [], []))

    # 1. Class-body annotated attributes (`x: int` or `x: int = 0`) and literal constants (`PI = 3.14`).
    for stmt in node.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            head = dotted(
                stmt.annotation.value
                if isinstance(stmt.annotation, ast.Subscript)
                else stmt.annotation
            ).split(".")[-1]
            if head == "ClassVar":
                continue
            py = stmt.target.id
            ty = mapper.map(stmt.annotation, f"{node.name}_{py}")
            if not ty.known or "impl Fn" in ty.rust():
                ctx.col.restore(snap)
                ctx.models.pop(node.name, None)
                return [todo_item(ctx, "PY2RS013", node, f"class {node.name}", "class")], None
            rust = snake(py)
            default_expr: ir.RExpr | None = None
            if stmt.value is not None:
                lw = CallLowerer(ctx, mapper)
                try:
                    default_expr = lw.coerce(lw.expr(stmt.value), ty)
                except Unsupported:
                    ctx.col.restore(snap)
                    ctx.models.pop(node.name, None)
                    return [todo_item(ctx, "PY2RS013", node, f"class {node.name}", "class")], None
            info.fields[py] = FieldInfo(py, rust, ty, default_expr)
            fields = [f for f in fields if f.name != rust]
            fields.append(ir.FieldDef(rust, ty, [], [], span=ir.span_of(stmt, ctx.col.file)))
        elif isinstance(stmt, ast.ClassDef):
            extra.append(
                todo_item(ctx, "PY2RS018", stmt, f"nested class {node.name}.{stmt.name}", "class")
            )
        elif isinstance(stmt, ast.Assign):
            cinfo = _class_const(ctx, stmt)
            if cinfo is not None:
                py_c, rust_c, ty_c, ir_c = cinfo
                info.consts[py_c] = (rust_c, ty_c)
                consts.append(ir_c)
            else:
                extra.append(
                    todo_item(ctx, "PY2RS013", stmt, f"class attribute in {node.name}", "class")
                )

    # 2. Fields discovered from `__init__` (`self.x = ...` / `self.x: T = ...` / `super().__init__`).
    init = _find_init(node)
    if init is None and parent_models:
        init = parent_models[0].init_node
    if init is not None:
        p_init = _parent_init_node(ctx, bases)
        raw_self = (init.args.posonlyargs + init.args.args)[0].arg
        expanded_body = _expand_tuple_self_assigns(
            _expand_super_init(init.body, raw_self, p_init), raw_self
        )
        init_expanded = copy.copy(init)
        init_expanded.body = expanded_body
        info.init_node = init_expanded
        param_names = {a.arg for a in init.args.posonlyargs + init.args.args + init.args.kwonlyargs}
        ana = analyze(init_expanded, param_names)
        try:
            init_sig, self_name = _build_method_sig(
                ctx,
                mapper,
                init_expanded,
                ana,
                strip_self=True,
                rust_override="new",
                ret_override=T(info.rust),
            )
        except Unsupported:
            ctx.col.restore(snap)
            ctx.models.pop(node.name, None)
            return [todo_item(ctx, "PY2RS013", node, f"class {node.name}", "class")], None
        assert self_name is not None
        lw = CallLowerer(ctx, mapper)
        lw.frames[0][self_name] = Var("self", T("&mut", T(info.rust)))
        for p in init_sig.params:
            lw.frames[0][p.name] = Var(p.rust, T("&mut", p.ty) if p.conv == "&mut" else p.ty)
        # Also infer local variable types assigned in __init__ (e.g. `n = len(xs); self.n = n`).
        for st in expanded_body:
            if isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name):
                lty = mapper.map(st.annotation, f"{node.name}_{st.target.id}")
                if lty.known:
                    lw.frames[0][st.target.id] = Var(local_name(st.target.id), lty)
            elif (
                isinstance(st, ast.Assign)
                and len(st.targets) == 1
                and isinstance(st.targets[0], ast.Name)
            ):
                try:
                    val = lw.expr(st.value)
                    if peel(val.ty).known:
                        lw.frames[0][st.targets[0].id] = Var(
                            local_name(st.targets[0].id), lw.store_ty(peel(val.ty))
                        )
                except Unsupported:
                    pass
            elif (
                isinstance(st, ast.AnnAssign)
                and isinstance(st.target, ast.Attribute)
                and isinstance(st.target.value, ast.Name)
                and st.target.value.id == self_name
            ):
                attr = st.target.attr
                if attr not in info.fields:
                    fty = mapper.map(st.annotation, f"{node.name}_{attr}")
                    if not fty.known or "impl Fn" in fty.rust():
                        ctx.col.restore(snap)
                        ctx.models.pop(node.name, None)
                        return [
                            todo_item(ctx, "PY2RS013", node, f"class {node.name}", "class")
                        ], None
                    rust = snake(attr)
                    info.fields[attr] = FieldInfo(attr, rust, fty, None)
                    fields.append(ir.FieldDef(rust, fty, [], [], span=ir.span_of(st, ctx.col.file)))
            elif isinstance(st, ast.Assign):
                for t in st.targets:
                    if (
                        isinstance(t, ast.Attribute)
                        and isinstance(t.value, ast.Name)
                        and t.value.id == self_name
                        and t.attr not in info.fields
                    ):
                        try:
                            val = lw.expr(st.value)
                        except Unsupported:
                            ctx.col.restore(snap)
                            ctx.models.pop(node.name, None)
                            return [
                                todo_item(ctx, "PY2RS013", node, f"class {node.name}", "class")
                            ], None
                        vty = peel(val.ty)
                        if not vty.known or vty.name in ("Iter", "Fn", "Future"):
                            ctx.col.restore(snap)
                            ctx.models.pop(node.name, None)
                            return [
                                todo_item(ctx, "PY2RS013", node, f"class {node.name}", "class")
                            ], None
                        fty = lw.store_ty(vty)
                        rust = snake(t.attr)
                        info.fields[t.attr] = FieldInfo(t.attr, rust, fty, None)
                        fields.append(
                            ir.FieldDef(rust, fty, [], [], span=ir.span_of(st, ctx.col.file))
                        )
        # Check any self.<attr> assigned inside nested branches of __init__.
        for attr, ann, val_node, st in _walk_self_attrs(expanded_body, self_name):
            if attr in info.fields:
                continue
            fty: RType | None = None
            if ann is not None:
                fty = mapper.map(ann, f"{node.name}_{attr}")
            elif val_node is not None:
                try:
                    v = lw.expr(val_node)
                    vty = peel(v.ty)
                    if vty.known and vty.name not in ("Iter", "Fn", "Future"):
                        fty = lw.store_ty(vty)
                except Unsupported:
                    fty = None
            if fty is None or not fty.known or "impl Fn" in fty.rust():
                ctx.col.restore(snap)
                ctx.models.pop(node.name, None)
                return [todo_item(ctx, "PY2RS013", node, f"class {node.name}", "class")], None
            rust = snake(attr)
            info.fields[attr] = FieldInfo(attr, rust, fty, None)
            fields.append(ir.FieldDef(rust, fty, [], [], span=ir.span_of(st, ctx.col.file)))

    # 3. Verify no method assigns an undeclared `self.<attr>` that isn't a field.
    for s in node.body:
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)) and s.name != "__init__":
            pos = s.args.posonlyargs + s.args.args
            if pos and not any(_tail(d) == "staticmethod" for d in s.decorator_list):
                sname = pos[0].arg
                for attr, _, _, _ in _walk_self_attrs(s.body, sname):
                    if attr not in info.fields:
                        ctx.col.restore(snap)
                        ctx.models.pop(node.name, None)
                        return [
                            todo_item(ctx, "PY2RS013", node, f"class {node.name}", "class")
                        ], None

    info.ir_fields = list(fields)
    info.binary = any("Vec<u8>" in f.ty.rust() for f in fields)
    has_dyn = any("dyn " in f.ty.rust() for f in fields)
    derives = (
        ["Clone"]
        if has_dyn
        else ctx.derives("Debug", "Clone", "PartialEq", "Serialize", "Deserialize")
    )
    if any(re.search(rf"\b{info.rust}\b", f.ty.rust()) for f in fields):
        extra.append(
            todo_item(ctx, "PY2RS048", node, f"recursive or generic model {node.name}", "class")
        )
    struct = ir.Struct(
        info.rust,
        fields,
        derives,
        docstring(node.body)[0],
        [],
        "pub ",
        span=ir.span_of(node, ctx.col.file),
    )

    deferred, method_todos = prepare_methods(
        ctx, mapper, node, info, parent_models=parent_models, consts=consts
    )
    has_todos = bool(extra or method_todos)
    if deferred is not None:
        deferred.has_struct_todos = has_todos
    return [struct, *mapper.flush(), *extra, *method_todos], deferred


def prepare_methods(
    ctx: Ctx,
    mapper: TypeMapper,
    node: ast.ClassDef,
    info: ModelInfo,
    *,
    parent_models: list[ModelInfo] | None = None,
    consts: list[ir.Const] | None = None,
) -> tuple[DeferredImpl | None, list[ir.Item]]:
    """Register method signatures on `info` and return a `DeferredImpl` + any per-method TODOs."""
    own_methods = [s for s in node.body if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))]
    own_names = {m.name for m in own_methods}
    inherited_methods: list[Func] = []
    for pm in parent_models or []:
        if "__init__" not in own_names and pm.init_node is not None:
            inherited_methods.append(pm.init_node)
            own_names.add("__init__")
        for mname, mnode in pm.method_nodes.items():
            if mname not in own_names:
                inherited_methods.append(mnode)
                own_names.add(mname)
    methods = [*own_methods, *inherited_methods]
    if not methods and not consts and not info.traits:
        return None, []

    deferred_list: list[DeferredMethod] = []
    todos: list[ir.Item] = []

    for m in methods:
        dec_names = [_tail(d) for d in m.decorator_list]
        if any(d in VALIDATOR_DECORATORS for d in dec_names):
            todos.append(todo_item(ctx, "PY2RS018", m, f"method {node.name}.{m.name}", "method"))
            continue
        if any(d not in ALLOWED_METHOD_DECORATORS for d in dec_names):
            todos.append(todo_item(ctx, "PY2RS013", m, f"method {node.name}.{m.name}", "method"))
            continue
        is_static = "staticmethod" in dec_names
        is_cls = "classmethod" in dec_names
        is_prop = "property" in dec_names
        if sum((is_static, is_cls, is_prop)) > 1:
            todos.append(todo_item(ctx, "PY2RS013", m, f"method {node.name}.{m.name}", "method"))
            continue
        if m.name.startswith("__") and m.name.endswith("__") and m.name not in SUPPORTED_DUNDERS:
            todos.append(todo_item(ctx, "PY2RS013", m, f"method {node.name}.{m.name}", "method"))
            continue
        if m.name == "__init__":
            if (
                info.source != "class"
                or is_static
                or is_cls
                or is_prop
                or isinstance(m, ast.AsyncFunctionDef)
            ):
                todos.append(
                    todo_item(ctx, "PY2RS013", m, f"method {node.name}.{m.name}", "method")
                )
                continue
            init_node = info.init_node or m
            start = ctx.col.mark()
            pnames = {
                a.arg
                for a in init_node.args.posonlyargs
                + init_node.args.args
                + init_node.args.kwonlyargs
            }
            ana = analyze(init_node, pnames)
            try:
                sig, self_name = _build_method_sig(
                    ctx,
                    mapper,
                    init_node,
                    ana,
                    strip_self=True,
                    rust_override="new",
                    ret_override=T(info.rust),
                )
            except Unsupported as exc:
                todos.append(todo_item(ctx, exc.code, exc.node or m, exc.construct, "method"))
                continue
            info.init_sig = sig
            deferred_list.append(
                DeferredMethod(
                    init_node,
                    node.name,
                    info,
                    "init",
                    sig,
                    ana,
                    self_name,
                    None,
                    int(not ctx.col.clean_since(start)),
                )
            )
            continue

        start = ctx.col.mark()
        pnames = {a.arg for a in m.args.posonlyargs + m.args.args + m.args.kwonlyargs} | {
            a.arg for a in (m.args.vararg, m.args.kwarg) if a
        }
        ana = analyze(m, pnames)
        try:
            if is_static:
                sig = build_sig(ctx, mapper, m, ana)
                self_name = None
                kind = "static"
            elif is_cls:
                sig, cls_arg = _build_method_sig(ctx, mapper, m, ana, strip_self=True)
                # Rewrite `cls(...)` calls inside `@classmethod` to `ClassName(...)`; reject dynamic `cls`.
                assert cls_arg is not None
                m_copy = copy.deepcopy(m)
                for n in ast.walk(m_copy):
                    if isinstance(n, ast.Name) and n.id == cls_arg:
                        n.id = node.name
                m = m_copy
                self_name = None
                is_static = True
                kind = "static"
            else:
                rust_ov = DUNDER_RUST_NAMES.get(m.name)
                ret_ov: RType | None = None
                if m.name == "__len__" and m.returns is None:
                    ret_ov = INT
                elif m.name in ("__str__", "__repr__") and m.returns is None:
                    ret_ov = STR
                sig, self_name = _build_method_sig(
                    ctx,
                    mapper,
                    m,
                    ana,
                    strip_self=True,
                    rust_override=rust_ov,
                    ret_override=ret_ov,
                )
                if m.name == "__len__":
                    if sig.params:
                        raise Unsupported("PY2RS013", f"__len__ on {node.name} takes extra args", m)
                    kind = "len"
                elif m.name == "__str__":
                    if sig.params:
                        raise Unsupported("PY2RS013", f"__str__ on {node.name} takes extra args", m)
                    kind = "str"
                elif m.name == "__repr__":
                    if sig.params:
                        raise Unsupported(
                            "PY2RS013", f"__repr__ on {node.name} takes extra args", m
                        )
                    kind = "repr"
                elif is_prop:
                    if sig.params:
                        raise Unsupported(
                            "PY2RS013", f"@property {node.name}.{m.name} takes args", m
                        )
                    kind = "property"
                else:
                    kind = "method"
        except Unsupported as exc:
            todos.append(todo_item(ctx, exc.code, exc.node or m, exc.construct, "method"))
            continue

        mutates = False
        if self_name is not None:
            mutates = (self_name in ana.attr_mut) or (
                ctx.cfg.shared == "off" and self_name in ana.method_mut
            )
        minfo = MethodInfo(
            name=m.name,
            rust=sig.rust,
            sig=sig,
            mutates_self=mutates,
            is_static=is_static,
            is_property=is_prop,
        )
        info.methods[m.name] = minfo
        info.method_nodes[m.name] = m
        deferred_list.append(
            DeferredMethod(
                m,
                node.name,
                info,
                kind,
                sig,
                ana,
                self_name,
                minfo,
                int(not ctx.col.clean_since(start)),
            )
        )

    # Transitive fixpoint for `mutates_self`: calling `self.mut_method()` makes caller `&mut self`.
    changed = True
    while changed:
        changed = False
        for dm in deferred_list:
            if dm.method_info is None or dm.method_info.mutates_self or dm.self_name is None:
                continue
            for n in ast.walk(dm.node):
                if (
                    isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Attribute)
                    and isinstance(n.func.value, ast.Name)
                    and n.func.value.id == dm.self_name
                ):
                    callee = info.methods.get(n.func.attr)
                    if callee is not None and callee.mutates_self:
                        dm.method_info.mutates_self = True
                        changed = True
                        break

    if not deferred_list and not consts and not info.traits:
        return None, todos
    return DeferredImpl(node.name, info, deferred_list, list(consts or []), node), todos


# -- method body lowering -----------------------------------------------------------------
def _mentions_name(node: ast.AST, name: str) -> bool:
    return any(isinstance(n, ast.Name) and n.id == name for n in ast.walk(node))


def _is_simple_self_assign(
    stmt: ast.stmt, self_name: str, fields: set[str]
) -> tuple[str, ast.expr] | None:
    if (
        isinstance(stmt, ast.Assign)
        and len(stmt.targets) == 1
        and isinstance(stmt.targets[0], ast.Attribute)
        and isinstance(stmt.targets[0].value, ast.Name)
        and stmt.targets[0].value.id == self_name
        and stmt.targets[0].attr in fields
    ):
        return stmt.targets[0].attr, stmt.value
    if (
        isinstance(stmt, ast.AnnAssign)
        and isinstance(stmt.target, ast.Attribute)
        and isinstance(stmt.target.value, ast.Name)
        and stmt.target.value.id == self_name
        and stmt.target.attr in fields
        and stmt.value is not None
    ):
        return stmt.target.attr, stmt.value
    return None


class _SelfFieldRewriter(ast.NodeTransformer):
    """Rewrite `self.<field>` to `__py2rs_self_<field>` inside complex `__init__` bodies."""

    def __init__(self, self_name: str, fields: set[str]) -> None:
        self.self_name = self_name
        self.fields = fields

    def visit_AnnAssign(self, node: ast.AnnAssign) -> ast.AST:
        if (
            isinstance(node.target, ast.Attribute)
            and isinstance(node.target.value, ast.Name)
            and node.target.value.id == self.self_name
            and node.target.attr in self.fields
            and node.value is not None
        ):
            target = ast.copy_location(
                ast.Name(id=f"__py2rs_self_{node.target.attr}", ctx=ast.Store()), node.target
            )
            value = self.visit(node.value)
            assert isinstance(value, ast.expr)
            return ast.copy_location(ast.Assign(targets=[target], value=value), node)
        return self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        self.generic_visit(node)
        if (
            isinstance(node.value, ast.Name)
            and node.value.id == self.self_name
            and node.attr in self.fields
        ):
            return ast.copy_location(ast.Name(id=f"__py2rs_self_{node.attr}", ctx=node.ctx), node)
        return node


def _lower_init(ctx: Ctx, mapper: TypeMapper, dm: DeferredMethod) -> ir.Function:
    node, sig, info, self_name = dm.node, dm.sig, dm.info, dm.self_name
    assert self_name is not None
    doc, body_nodes = docstring(node.body)
    field_names = set(info.fields)

    params = [
        ir.Param(p.rust, T("&mut", p.ty) if p.conv == "&mut" else p.ty, p.mutable)
        for p in sig.params
    ]
    ret_ty = T("Self")
    ret = T("Result", ret_ty, T("rt::PyError")) if sig.fallible else ret_ty

    # Try the idiomatic fast path: prefix statements that do not mention `self`,
    # followed by top-level `self.<field> = <expr>` assignments that do not read `self`.
    prefix: list[ast.stmt] = []
    assigns: dict[str, ast.expr] = {}
    fast = True
    seen_assign = False
    for s in body_nodes:
        if isinstance(s, ast.Pass):
            continue
        pair = _is_simple_self_assign(s, self_name, field_names)
        if pair is not None:
            attr, val = pair
            if attr in assigns or _mentions_name(val, self_name):
                fast = False
                break
            assigns[attr] = val
            seen_assign = True
        elif not seen_assign and not _mentions_name(s, self_name):
            prefix.append(s)
        else:
            fast = False
            break

    if fast and all(f.py_name in assigns or f.default is not None for f in info.fields.values()):
        lw = StmtLowerer(ctx, mapper, ret_ty)
        lw.mutated, lw.hoist, lw.leaky = dm.ana.mutated, dm.ana.hoist, dm.ana.leaky_for
        lw.container_mut = dm.ana.method_mut | dm.ana.attr_mut
        lw.reassigned = dm.ana.reassigned
        lw.fallible = sig.fallible
        if sig.propagates:
            lw.catch_stack.append(set(sig.propagates))
        for p in sig.params:
            lw.frames[0][p.name] = Var(p.rust, T("&mut", p.ty) if p.conv == "&mut" else p.ty)
        stmts = lw.block(prefix, tail=False, after=prefix[0].lineno - 1 if prefix else node.lineno)
        parts: list[tuple[str, ir.RExpr]] = []
        failed = False
        for f in info.fields.values():
            if f.py_name in assigns:
                try:
                    val_expr = lw.coerce(lw.expr(assigns[f.py_name]), f.ty)
                except Unsupported as exc:
                    marker = ctx.col.todo(exc.code, exc.node or assigns[f.py_name], exc.construct)
                    stmts.append(ir.TodoS(marker))
                    failed = True
                    break
            else:
                assert f.default is not None
                val_expr = ir.dup(f.default)
            parts.append((f.rust, val_expr))
        if not failed:
            lit: ir.RExpr = ir.StructLit(name="Self", fields=parts, ty=ret_ty)
            if sig.fallible:
                lit = ir.Call(func=ir.Path(path="Ok"), args=[lit], ty=ret)
            stmts.append(ir.Return(lit, tail=True))
        fn = ir.Function(
            "new", params, ret, stmts, doc, "pub ", False, span=ir.span_of(node, ctx.col.file)
        )
        ownership.apply(fn)
        return fn

    # General path: rewrite `self.<field>` -> `__py2rs_self_<field>` and build `Self { ... }` at end.
    assigned_anywhere = {
        attr for attr, _, val, _ in _walk_self_attrs(body_nodes, self_name) if val is not None
    }
    missing_fields = [
        f.py_name
        for f in info.fields.values()
        if f.py_name not in assigned_anywhere and f.default is None
    ]
    if missing_fields:
        marker = ctx.col.todo(
            "PY2RS013",
            node,
            f"__init__ on {dm.cls_name} does not assign field {missing_fields[0]}",
            kind="method",
        )
        return ir.Function(
            "new",
            params,
            ret,
            [ir.TodoS(marker)],
            doc,
            "pub ",
            False,
            span=ir.span_of(node, ctx.col.file),
        )
    rewritten_stmts = [
        _SelfFieldRewriter(self_name, field_names).visit(copy.deepcopy(s)) for s in body_nodes
    ]
    for st in rewritten_stmts:
        ast.fix_missing_locations(st)
    has_remaining_self = any(_mentions_name(st, self_name) for st in rewritten_stmts)
    has_early_return = any(
        isinstance(n, ast.Return) for st in rewritten_stmts for n in ast.walk(st)
    )
    if has_remaining_self or has_early_return:
        marker = ctx.col.todo("PY2RS013", node, f"complex __init__ on {dm.cls_name}", kind="method")
        return ir.Function(
            "new",
            params,
            ret,
            [ir.TodoS(marker)],
            doc,
            "pub ",
            False,
            span=ir.span_of(node, ctx.col.file),
        )

    fake_fn = ast.FunctionDef(
        name="new",
        args=node.args,
        body=rewritten_stmts,
        decorator_list=[],
        returns=None,
        type_params=[],
    )
    ast.copy_location(fake_fn, node)
    pnames = {p.name for p in sig.params}
    rewritten_ana = analyze(fake_fn, pnames)
    lw = StmtLowerer(ctx, mapper, UNIT)
    lw.mutated = rewritten_ana.mutated | {f"__py2rs_self_{f}" for f in field_names}
    lw.hoist = rewritten_ana.hoist | {f"__py2rs_self_{f}" for f in field_names}
    lw.leaky = rewritten_ana.leaky_for
    lw.container_mut = rewritten_ana.method_mut | rewritten_ana.attr_mut
    lw.reassigned = rewritten_ana.reassigned
    lw.fallible = sig.fallible
    if sig.propagates:
        lw.catch_stack.append(set(sig.propagates))
    for p in sig.params:
        lw.frames[0][p.name] = Var(p.rust, T("&mut", p.ty) if p.conv == "&mut" else p.ty)
    decls: list[ir.RStmt] = []
    for f in info.fields.values():
        vname = f"__py2rs_self_{f.py_name}"
        rname = f"self_{f.rust}"
        var = Var(rname, f.ty)
        lw.frames[0][vname] = var
        lw.hoisted[vname] = var
        init_e = ir.dup(f.default) if f.default is not None else None
        decls.append(ir.Let(ir.PVar(rname, True), f.ty, init_e))
    stmts = lw.block(
        rewritten_stmts,
        tail=False,
        after=rewritten_stmts[0].lineno - 1 if rewritten_stmts else node.lineno,
    )
    parts: list[tuple[str, ir.RExpr]] = [
        (f.rust, ir.Var(name=f"self_{f.rust}", ty=f.ty)) for f in info.fields.values()
    ]
    lit = ir.StructLit(name="Self", fields=parts, ty=ret_ty)
    if sig.fallible:
        lit = ir.Call(func=ir.Path(path="Ok"), args=[lit], ty=ret)
    fn = ir.Function(
        "new",
        params,
        ret,
        decls + stmts + [ir.Return(lit, tail=True)],
        doc,
        "pub ",
        False,
        span=ir.span_of(node, ctx.col.file),
    )
    ownership.apply(fn)
    return fn


def _lower_method(ctx: Ctx, mapper: TypeMapper, dm: DeferredMethod) -> ir.Function:
    node, sig, info = dm.node, dm.sig, dm.info
    first_todo = len(ctx.col.todos)
    doc, body_nodes = docstring(node.body)
    gen = _is_generator(node)
    if gen is not None:
        body: list[ir.RStmt] = [ir.TodoS(ctx.col.todo("PY2RS027", gen, f"generator {node.name}"))]
    else:
        body = _method_body_devirt(ctx, mapper, dm, body_nodes)
    params: list[ir.Param] = []
    if dm.self_name is not None and dm.method_info is not None:
        self_ty = T("&mut", T(info.rust)) if dm.method_info.mutates_self else T("&", T(info.rust))
        params.append(ir.Param("self", self_ty))
    params += [
        ir.Param(p.rust, T("&mut", p.ty) if p.conv == "&mut" else p.ty, p.mutable)
        for p in sig.params
    ]
    ret = T("Result", sig.ret, T("rt::PyError")) if sig.fallible else sig.ret
    fn = ir.Function(
        sig.rust,
        params,
        ret,
        body,
        doc,
        "pub ",
        isinstance(node, ast.AsyncFunctionDef),
        span=ir.span_of(node, ctx.col.file),
    )
    ownership.apply(fn)
    reason = review_reason(ctx, node)
    if reason:
        ctx.col.diag(
            "PY2RS030",
            node,
            f"{dm.cls_name}.{node.name}: {reason}",
            severity="info",
            construct=node.name,
        )
        for t in ctx.col.todos[first_todo:]:
            if not t.review_reason:
                t.review_reason = reason
    return fn


def _method_body_devirt(
    ctx: Ctx, mapper: TypeMapper, dm: DeferredMethod, body: list[ast.stmt]
) -> list[ir.RStmt]:
    """Run `_body_devirt` for static methods or the equivalent with `self` pre-bound."""
    if dm.self_name is None:
        return _body_devirt(ctx, mapper, dm.node, body, dm.sig, dm.ana)
    from ..passes.devirt import find_plain
    from .funcs import DEFAULTABLE, _fall_off_end

    plain = (
        find_plain(
            dm.node,
            (ctx.sigs.keys() | ctx.imports.keys() | ctx.consts.keys() | ctx.models.keys()),
        )
        - dm.ana.hoist
        - {dm.self_name}
        if ctx.cfg.shared != "off" and ctx.cfg.devirtualize
        else set()
    )
    assert dm.method_info is not None
    self_ty = T("&mut", T(dm.info.rust)) if dm.method_info.mutates_self else T("&", T(dm.info.rust))
    while True:
        snap = ctx.col.snapshot()
        try:
            lw = StmtLowerer(ctx, mapper, dm.sig.ret)
            lw.plain_py = plain
            lw.mutated, lw.hoist, lw.leaky = dm.ana.mutated, dm.ana.hoist, dm.ana.leaky_for
            lw.container_mut = dm.ana.method_mut | dm.ana.attr_mut
            lw.reassigned = dm.ana.reassigned
            lw.late_bound = dm.ana.late_bound
            lw.loop_inplace = set() if lw.shared else dm.ana.loop_inplace
            lw.fallible = dm.sig.fallible
            if dm.sig.propagates:
                lw.catch_stack.append(set(dm.sig.propagates))
            lw.frames[0][dm.self_name] = Var("self", self_ty)
            for p in dm.sig.params:
                lw.frames[0][p.name] = Var(p.rust, T("&mut", p.ty) if p.conv == "&mut" else p.ty)
            stmts = lw.block(body, tail=True, after=body[0].lineno - 1 if body else dm.node.lineno)
            decls: list[ir.RStmt] = []
            for py_name, var in lw.hoisted.items():
                ty = var.ty if var.ty.name != "?" else None
                init = None
                if py_name in dm.ana.hoist_default and var.ty.name in DEFAULTABLE:
                    init = ir.Call(func=ir.Path(path="Default::default"), ty=var.ty)
                elif py_name in dm.ana.hoist_default:
                    what = f"{py_name} is assigned in a try block and read after a handler falls through"
                    init = ir.TodoX(marker=ctx.col.todo("PY2RS012", dm.node, what))
                decls.append(ir.Let(ir.PVar(var.rust, True), ty, init))
            done: list[ir.RStmt] = []
            if dm.sig.ret == UNIT:
                if dm.sig.fallible:
                    ok_unit = ir.Call(func=ir.Path(path="Ok"), args=[ir.Lit(kind="unit")])
                    done.append(ir.Return(ok_unit, tail=True))
            elif not (stmts and isinstance(stmts[-1], ir.Return)):
                done.append(_fall_off_end(lw, dm.sig, dm.node))
            return decls + stmts + done
        except NotFresh as retry:
            ctx.col.restore(snap)
            plain = plain - {retry.name}


def lower_impl(ctx: Ctx, mapper: TypeMapper, deferred: DeferredImpl) -> list[ir.Item]:
    """Lower all deferred methods of a class into `impl Target { ... }` (+ optional `impl Default`)."""
    fns: list[ir.Function] = []
    has_len = False
    has_is_empty = False
    zero_arg_new = False
    for dm in deferred.methods:
        with ctx.col.enclosing(f"{deferred.cls_name}.{dm.node.name}"):
            if dm.kind == "init":
                fn = _lower_init(ctx, mapper, dm)
                if not dm.sig.params and not dm.sig.fallible and not dm.sig.is_async:
                    zero_arg_new = True
            else:
                fn = _lower_method(ctx, mapper, dm)
                if fn.name == "len" and dm.self_name is not None:
                    has_len = True
                if fn.name == "is_empty":
                    has_is_empty = True
            fns.append(fn)
    if has_len and not has_is_empty:
        len_fn = next(f for f in fns if f.name == "len")
        if len_fn.ret == INT:
            is_empty_body: list[ir.RStmt] = [
                ir.Return(
                    ir.Bin(
                        op="==",
                        left=ir.method(
                            ir.Var(name="self", ty=T("&", T(deferred.info.rust))), "len", ty=INT
                        ),
                        right=ir.lit("int", 0, INT),
                        ty=T("bool"),
                    ),
                    tail=True,
                )
            ]
            fns.append(
                ir.Function(
                    "is_empty",
                    [ir.Param("self", T("&", T(deferred.info.rust)))],
                    T("bool"),
                    is_empty_body,
                    vis="pub ",
                )
            )
    items: list[ir.Item] = []
    if fns or deferred.consts:
        items.append(
            ir.ImplBlock(
                target=deferred.info.rust,
                methods=fns,
                consts=deferred.consts,
                span=ir.span_of(deferred.class_node, ctx.col.file),
            )
        )
    if zero_arg_new:
        default_fn = ir.Function(
            "default",
            [],
            T("Self"),
            [ir.Return(ir.Call(func=ir.Path(path="Self::new"), args=[], ty=T("Self")), tail=True)],
            vis="",
        )
        items.append(ir.ImplBlock(target=deferred.info.rust, methods=[default_fn], trait="Default"))
    if deferred.info.traits:
        from .traits import build_trait_impls

        items.extend(build_trait_impls(ctx, deferred.cls_name, deferred.info, deferred.class_node))
    return items
