"""Python `Protocol` / `ABC` -> Rust `pub trait` + `impl Trait for Struct` blocks."""

from __future__ import annotations

import ast
import copy
from dataclasses import dataclass, field

from ..frontend.names import camel, snake
from ..ir import nodes as ir
from ..ir.rtypes import SHARED, UNIT, RType, T, is_copy, peel, trait_name_of
from ..ir.types import TypeMapper, dotted
from ..passes import ownership
from ..passes.analysis import Analysis, analyze
from .calls import CallLowerer
from .context import Ctx, FieldInfo, FuncSig, MethodInfo, ModelInfo, TraitInfo
from .funcs import Func, docstring, todo_item
from .lowerer import NotFresh, Unsupported, Var
from .stmts import StmtLowerer


@dataclass
class DeferredTraitMethod:
    node: Func
    cls_name: str
    info: TraitInfo
    sig: FuncSig
    ana: Analysis
    self_name: str
    method_info: MethodInfo
    is_abstract: bool


@dataclass
class DeferredTrait:
    cls_name: str
    info: TraitInfo
    methods: list[DeferredTraitMethod] = field(default_factory=list)
    class_node: ast.ClassDef | None = None


def _tail(node: ast.expr) -> str:
    return dotted(node.func if isinstance(node, ast.Call) else node).split(".")[-1]


def _is_abstract_body(body: list[ast.stmt]) -> bool:
    _, rest = docstring(body)
    if not rest:
        return True
    return all(
        isinstance(s, ast.Pass)
        or (
            isinstance(s, ast.Expr)
            and isinstance(s.value, ast.Constant)
            and s.value.value is Ellipsis
        )
        for s in rest
    )


def _find_init(node: ast.ClassDef) -> ast.FunctionDef | None:
    for s in node.body:
        if isinstance(s, ast.FunctionDef) and s.name == "__init__":
            return s
    return None


def register_trait(ctx: Ctx, node: ast.ClassDef) -> None:
    ctx.traits[node.name] = TraitInfo(camel(node.name))


def lower_trait_class(
    ctx: Ctx, mapper: TypeMapper, node: ast.ClassDef
) -> tuple[list[ir.Item], DeferredTrait | None]:
    """Register trait methods & optional ABC `__init__` fields; return (extra_todos, DeferredTrait)."""
    from .classes import _build_method_sig, _expand_tuple_self_assigns

    tinfo = ctx.traits.get(node.name)
    if tinfo is None:
        tinfo = TraitInfo(camel(node.name))
        ctx.traits[node.name] = tinfo
    tinfo.methods.clear()
    tinfo.abstract_methods.clear()
    tinfo.init_fields.clear()
    tinfo.init_node = None

    todos: list[ir.Item] = []

    # 1. Optional `__init__` on an ABC (e.g. `self._name = name`): record fields for subclasses
    # and register synthetic field getters on the trait so default methods can read `self._name`.
    init = _find_init(node)
    if init is not None:
        tinfo.init_node = init
        pnames = {a.arg for a in init.args.posonlyargs + init.args.args + init.args.kwonlyargs}
        ana = analyze(init, pnames)
        try:
            init_sig, self_name = _build_method_sig(
                ctx, mapper, init, ana, strip_self=True, rust_override="new", ret_override=UNIT
            )
            assert self_name is not None
            lw = CallLowerer(ctx, mapper)
            for p in init_sig.params:
                lw.frames[0][p.name] = Var(p.rust, T("&mut", p.ty) if p.conv == "&mut" else p.ty)
            for st in _expand_tuple_self_assigns(init.body, self_name):
                if (
                    isinstance(st, ast.AnnAssign)
                    and isinstance(st.target, ast.Attribute)
                    and isinstance(st.target.value, ast.Name)
                    and st.target.value.id == self_name
                ):
                    attr = st.target.attr
                    fty = mapper.map(st.annotation, f"{node.name}_{attr}")
                    if fty.known:
                        tinfo.init_fields[attr] = FieldInfo(attr, snake(attr), fty, None)
                elif isinstance(st, ast.Assign):
                    for t in st.targets:
                        if (
                            isinstance(t, ast.Attribute)
                            and isinstance(t.value, ast.Name)
                            and t.value.id == self_name
                            and t.attr not in tinfo.init_fields
                        ):
                            try:
                                val = lw.expr(st.value)
                                vty = peel(val.ty)
                                if vty.known and vty.name not in ("Iter", "Fn", "Future"):
                                    tinfo.init_fields[t.attr] = FieldInfo(
                                        t.attr, snake(t.attr), lw.store_ty(vty), None
                                    )
                            except Unsupported:
                                pass
        except Unsupported:
            pass

    for f in tinfo.init_fields.values():
        gname = f"py2rs_field_{f.rust}"
        gsig = FuncSig(gname, gname, [], f.ty)
        tinfo.methods[gname] = MethodInfo(gname, gname, gsig, mutates_self=False)

    # 2. Register trait methods (required abstract + concrete default methods).
    deferred_methods: list[DeferredTraitMethod] = []
    for s in node.body:
        if not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if s.name == "__init__":
            continue
        decs = [_tail(d) for d in s.decorator_list]
        if "classmethod" in decs or "staticmethod" in decs:
            todos.append(todo_item(ctx, "PY2RS013", s, f"method {node.name}.{s.name}", "method"))
            continue
        if isinstance(s, ast.AsyncFunctionDef):
            todos.append(
                todo_item(ctx, "PY2RS013", s, f"async trait method {node.name}.{s.name}", "method")
            )
            continue
        is_abs = "abstractmethod" in decs or _is_abstract_body(s.body)
        is_prop = "property" in decs
        if any(d not in ("abstractmethod", "property") for d in decs):
            todos.append(todo_item(ctx, "PY2RS013", s, f"method {node.name}.{s.name}", "method"))
            continue
        pnames = {a.arg for a in s.args.posonlyargs + s.args.args + s.args.kwonlyargs} | {
            a.arg for a in (s.args.vararg, s.args.kwarg) if a
        }
        ana = analyze(s, pnames)
        try:
            sig, self_name = _build_method_sig(ctx, mapper, s, ana, strip_self=True)
        except Unsupported as exc:
            todos.append(todo_item(ctx, exc.code, exc.node or s, exc.construct, "method"))
            continue
        assert self_name is not None
        mutates = (not is_abs) and (
            self_name in ana.attr_mut or (ctx.cfg.shared == "off" and self_name in ana.method_mut)
        )
        minfo = MethodInfo(
            name=s.name,
            rust=sig.rust,
            sig=sig,
            mutates_self=mutates,
            is_static=False,
            is_property=is_prop,
        )
        tinfo.methods[s.name] = minfo
        if is_abs:
            tinfo.abstract_methods.add(s.name)
        deferred_methods.append(
            DeferredTraitMethod(s, node.name, tinfo, sig, ana, self_name, minfo, is_abs)
        )

    return [*mapper.flush(), *todos], DeferredTrait(node.name, tinfo, deferred_methods, node)


class _TraitFieldReadRewriter(ast.NodeTransformer):
    """Rewrite `self.<init_field>` reads in an ABC default method to `self.py2rs_field_<rust>()`."""

    def __init__(self, self_name: str, fields: dict[str, FieldInfo]) -> None:
        self.self_name = self_name
        self.fields = fields

    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        self.generic_visit(node)
        if (
            isinstance(node.ctx, ast.Load)
            and isinstance(node.value, ast.Name)
            and node.value.id == self.self_name
            and node.attr in self.fields
        ):
            gname = f"py2rs_field_{self.fields[node.attr].rust}"
            attr = ast.copy_location(
                ast.Attribute(value=node.value, attr=gname, ctx=ast.Load()), node
            )
            return ast.copy_location(ast.Call(func=attr, args=[], keywords=[]), node)
        return node


def lower_trait_def(ctx: Ctx, mapper: TypeMapper, deferred: DeferredTrait) -> list[ir.Item]:
    """Emit `pub trait Name { ... }` with abstract signatures + concrete default method bodies."""
    tinfo = deferred.info
    fns: list[ir.Function] = []
    self_ref_ty = T("&", ctx.trait_obj_ty(tinfo.rust))

    for f in tinfo.init_fields.values():
        gname = f"py2rs_field_{f.rust}"
        fns.append(
            ir.Function(
                gname,
                [ir.Param("self", self_ref_ty)],
                f.ty,
                [],
                vis="",
                abstract=True,
            )
        )

    for dm in deferred.methods:
        with ctx.col.enclosing(f"{deferred.cls_name}.{dm.node.name}"):
            doc, body_nodes = docstring(dm.node.body)
            self_ty = (
                T("&mut", ctx.trait_obj_ty(tinfo.rust))
                if dm.method_info.mutates_self
                else self_ref_ty
            )
            params = [ir.Param("self", self_ty)] + [
                ir.Param(p.rust, T("&mut", p.ty) if p.conv == "&mut" else p.ty, p.mutable)
                for p in dm.sig.params
            ]
            ret = T("Result", dm.sig.ret, T("rt::PyError")) if dm.sig.fallible else dm.sig.ret
            if dm.is_abstract:
                fns.append(
                    ir.Function(
                        dm.sig.rust,
                        params,
                        ret,
                        [],
                        doc,
                        vis="",
                        abstract=True,
                        span=ir.span_of(dm.node, ctx.col.file),
                    )
                )
                continue
            rewritten = [
                _TraitFieldReadRewriter(dm.self_name, tinfo.init_fields).visit(copy.deepcopy(st))
                for st in body_nodes
            ]
            for st in rewritten:
                ast.fix_missing_locations(st)
            body = _lower_trait_method_body(ctx, mapper, dm, rewritten, self_ty)
            fn = ir.Function(
                dm.sig.rust,
                params,
                ret,
                body,
                doc,
                vis="",
                span=ir.span_of(dm.node, ctx.col.file),
            )
            ownership.apply(fn)
            fns.append(fn)

    doc = docstring(deferred.class_node.body)[0] if deferred.class_node else []
    return [
        ir.TraitDef(
            name=tinfo.rust,
            methods=fns,
            doc=doc,
            span=ir.span_of(deferred.class_node, ctx.col.file),
        )
    ]


def _lower_trait_method_body(
    ctx: Ctx,
    mapper: TypeMapper,
    dm: DeferredTraitMethod,
    body: list[ast.stmt],
    self_ty: RType,
) -> list[ir.RStmt]:
    from .funcs import DEFAULTABLE, _fall_off_end

    plain: set[str] = set()
    while True:
        snap = ctx.col.snapshot()
        try:
            lw = StmtLowerer(ctx, mapper, dm.sig.ret)
            lw.plain_py = plain
            lw.mutated, lw.hoist, lw.leaky = dm.ana.mutated, dm.ana.hoist, dm.ana.leaky_for
            lw.container_mut = dm.ana.method_mut | dm.ana.attr_mut
            lw.reassigned = dm.ana.reassigned
            lw.late_bound = dm.ana.late_bound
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


def build_trait_impls(
    ctx: Ctx, cls_name: str, info: ModelInfo, class_node: ast.ClassDef | None
) -> list[ir.ImplBlock]:
    """Generate `impl Trait for Target` forwarding blocks for each trait `info` inherits."""
    blocks: list[ir.ImplBlock] = []
    for tname in info.traits:
        tinfo = ctx.traits.get(tname)
        if tinfo is None:
            continue
        impl_methods: list[ir.Function] = []
        for f in tinfo.init_fields.values():
            gname = f"py2rs_field_{f.rust}"
            body_stmts: list[ir.RStmt]
            if f.py_name in info.fields:
                field_expr: ir.RExpr = ir.Attr(
                    base=ir.Var(name="self", ty=T("&", T(info.rust))), name=f.rust, ty=f.ty
                )
                if not is_copy(f.ty):
                    field_expr = ir.CloneX(operand=field_expr, ty=f.ty)
                body_stmts = [ir.Return(field_expr, tail=True)]
            else:
                marker = ctx.col.todo(
                    "PY2RS013",
                    class_node,
                    f"{cls_name} missing trait field {f.py_name}",
                    kind="method",
                )
                body_stmts = [ir.TodoS(marker)]
            impl_methods.append(
                ir.Function(
                    gname,
                    [ir.Param("self", T("&", T(info.rust)))],
                    f.ty,
                    body_stmts,
                    vis="",
                )
            )
        for mname, tm in tinfo.methods.items():
            if mname.startswith("py2rs_field_"):
                continue
            cm = info.methods.get(mname)
            self_ty = T("&mut", T(info.rust)) if tm.mutates_self else T("&", T(info.rust))
            params = [ir.Param("self", self_ty)] + [
                ir.Param(p.rust, T("&mut", p.ty) if p.conv == "&mut" else p.ty, p.mutable)
                for p in tm.sig.params
            ]
            ret = T("Result", tm.sig.ret, T("rt::PyError")) if tm.sig.fallible else tm.sig.ret
            if cm is None:
                if mname in tinfo.abstract_methods:
                    marker = ctx.col.todo(
                        "PY2RS013",
                        class_node,
                        f"{cls_name} does not implement abstract method {tname}.{mname}",
                        kind="method",
                    )
                    impl_methods.append(
                        ir.Function(tm.rust, params, ret, [ir.TodoS(marker)], vis="")
                    )
                continue
            # Forward to the inherent method `Self::<cm.rust>(self, args...)`.
            call_args: list[ir.RExpr] = [ir.Var(name=p.rust, ty=p.ty) for p in tm.sig.params]
            call: ir.RExpr = ir.Call(
                func=ir.Path(path=f"{info.rust}::{cm.rust}"),
                args=[ir.Var(name="self", ty=self_ty), *call_args],
                ty=cm.sig.ret,
            )
            if cm.sig.fallible and tm.sig.fallible:
                call = ir.Question(operand=call, ty=cm.sig.ret)
            ret_expr = _coerce_trait_return(ctx, call, cm.sig.ret, tm.sig.ret)
            if tm.sig.fallible:
                ret_expr = ir.Call(func=ir.Path(path="Ok"), args=[ret_expr], ty=ret)
            impl_methods.append(
                ir.Function(
                    tm.rust,
                    params,
                    ret,
                    [ir.Return(ret_expr, tail=True)],
                    vis="",
                )
            )
        blocks.append(ir.ImplBlock(target=info.rust, methods=impl_methods, trait=tinfo.rust))
    return blocks


def _coerce_trait_return(ctx: Ctx, expr: ir.RExpr, src: RType, dst: RType) -> ir.RExpr:
    """Coerce a covariant concrete return (`Shared<Circle>` or `Circle`) to `Rc<dyn Transformable>`."""
    target_trait = trait_name_of(dst)
    if target_trait is None or trait_name_of(src) == target_trait:
        return expr
    inner = expr
    if src.name == SHARED:
        inner = ir.CloneX(operand=ir.method(expr, "borrow", ty=src.args[0]), ty=src.args[0])
    wrapped = ir.Call(func=ir.Path(path=f"{dst.name}::new"), args=[inner], ty=dst)
    return ir.Cast(operand=wrapped, ty=dst)
