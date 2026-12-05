"""Module-level translation: imports, aliases, constants, classes and functions in source order."""

from __future__ import annotations

import ast
from collections import Counter
from dataclasses import dataclass

from ..ir import nodes as ir
from ..ir.rtypes import BOOL, FLOAT, INT, STR, T, peel
from ..ir.types import TypeMapper, dotted
from ..lower.calls import CallLowerer
from ..lower.context import CONSUMED_MODULES, ConstInfo, Ctx, FuncSig, ModelInfo
from ..lower.funcs import build_sig, convention, docstring, lower_function, todo_item
from ..lower.lowerer import Unsupported
from ..lower.models import lower_class, lower_newtype, register_class
from ..lower.testing import is_fixture, is_test_class, is_test_function, is_test_module, lower_tests
from ..lower.validation import enforceable_meta, read_config
from ..passes import ownership
from ..passes.analysis import Analysis, analyze
from ..passes.raises import analyze_raises
from .names import camel, const_name
from .project_imports import project_import

TYPE_HEADS = {
    "Optional", "Union", "Literal", "Annotated", "List", "Dict", "Set", "Tuple", "FrozenSet", "Sequence",
    "Mapping", "list", "dict", "set", "tuple", "frozenset", "Callable", "Final",
}  # fmt: skip
CONST_FNS = {
    f"rt::{n}" for n in ("add", "sub", "mul", "neg", "abs", "pow")
}  # `const fn`s in the runtime crate
LOGGER_FACTORIES = {"getLogger", "get_logger", "getlogger"}
SIMPLE_TYPES = {"str", "int", "float", "bool", "bytes", "Any", "object"}


@dataclass
class Deferred:
    """A function whose signature is known; its body is lowered after all signatures exist."""

    node: ast.FunctionDef | ast.AsyncFunctionDef
    sig: FuncSig
    ana: Analysis
    todos_before: int
    todos_sig: int


@dataclass
class Build:
    module: ir.Module
    stats: Counter[str]


def looks_like_type(ctx: Ctx, node: ast.expr) -> bool:
    if isinstance(node, ast.Name):
        return (
            node.id in SIMPLE_TYPES
            or node.id in ctx.models
            or node.id in ctx.enums
            or node.id in ctx.aliases
        )
    if isinstance(node, ast.Subscript):
        return dotted(node.value).split(".")[-1] in TYPE_HEADS
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return looks_like_type(ctx, node.left) and looks_like_type(ctx, node.right)
    return isinstance(node, ast.Constant) and node.value is None


def ast_depth(node: ast.AST) -> int:
    """Maximum nesting depth of `node` (iterative, so hostile input cannot overflow the stack)."""
    deepest, stack = 0, [(node, 1)]
    while stack:
        n, d = stack.pop()
        deepest = max(deepest, d)
        stack.extend((c, d + 1) for c in ast.iter_child_nodes(n))
    return deepest


# -- imports ------------------------------------------------------------------------------
def lower_import(ctx: Ctx, node: ast.Import | ast.ImportFrom) -> list[ir.Item]:
    items: list[ir.Item] = []
    if isinstance(node, ast.ImportFrom):
        module = ("." * node.level) + (node.module or "")
        pairs = [(module, a.name, a.asname or a.name) for a in node.names]
    else:
        pairs = [(a.name, "", a.asname or a.name.split(".")[0]) for a in node.names]
    for alias, (module, name, local) in zip(node.names, pairs, strict=True):
        full = f"{module}.{name}" if name else module
        if full in ctx.cfg.model_bases:
            continue  # registered by `register_model_bases` before the classes
        inside = project_import(ctx, node, alias)
        if inside is not None:
            items += inside
            continue
        if module in CONSUMED_MODULES or module.split(".")[0] == "pydantic":
            continue
        if (
            name or module.split(".")[-1]
        ) in ctx.cfg.type_map:  # datetime, uuid, decimal: mapped types
            continue
        mapped = ctx.cfg.import_map.get(module)
        library = any(k == full or k.startswith(full + ".") for k in ctx.cfg.library_map)
        if mapped is not None:
            ctx.imports[local] = full
            ctx.opaque.add(local)
            target = f"{mapped}::{name}" if name else mapped
            ctx.uses.append(f"use {target}{' as ' + local if local != name else ''};")
        elif library:
            ctx.imports[local] = full if name else module
        else:
            # Not a TODO: nothing can be patched into an import. Every USE of the name is its
            # own TODO; the comment and the diagnostic keep the import visible.
            root = module.lstrip(".").split(".")[0] or "."
            ctx.imports_unmapped[root] = ctx.imports_unmapped.get(root, 0) + 1
            ctx.col.diag(
                "PY2RS010", node, f"import {full} is not mapped", construct=f"import {full}"
            )
            items.append(ir.CommentItem([f"// python2rust PY2RS010: import {full} is not mapped"]))
    return items


# -- constants ----------------------------------------------------------------------------
def _literal_kind(node: ast.expr) -> type | None:
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        node = node.operand
    if isinstance(node, ast.Constant) and isinstance(node.value, (bool, int, float, str)):
        return type(node.value)
    return None


def lower_const(
    ctx: Ctx, mapper: TypeMapper, name: str, ann: ast.expr | None, value: ast.expr, stmt: ast.stmt
) -> list[ir.Item]:
    rust = const_name(name)
    lw = CallLowerer(ctx, mapper)  # constants may call builtins and library functions
    span = ir.span_of(stmt, ctx.col.file)
    declared = mapper.map(ann, rust) if ann is not None else None
    try:
        if (
            isinstance(value, (ast.List, ast.Tuple))
            and value.elts
            and len({_literal_kind(e) for e in value.elts}) == 1
            and _literal_kind(value.elts[0])
            not in (None, str)  # str lists are `Vec<String>` statics
        ):
            elems = [lw.expr(e) for e in value.elts]
            ety = peel(elems[0].ty)
            arr = ir.Ref(operand=ir.ArrayX(elems=elems))
            ctx.consts[name] = ConstInfo(rust, T("Vec", ety), True)
            return [ir.Const(rust, T("&", T("[]", ety)), arr, "const", "pub ", span=span)]
        e = lw.expr(value)
        ty = peel(e.ty)
        if declared is not None and not ty.known:
            ty = declared
        if ty.name in ("Iter", "Fn", "Future"):
            raise Unsupported("PY2RS032", f"module value {name} is a lazy {ty.name}", stmt)
        if ty.known and not (_const_evaluable(e) and ty in (INT, FLOAT, BOOL, STR)):
            if name in ctx.mutated_globals:
                raise Unsupported(
                    "PY2RS032", f"module value {name} is mutated by functions (shared state)", stmt
                )
            ctx.consts[name] = ConstInfo(f"&*{rust}", ty, True)  # computed once, on first use
            return [ir.Const(rust, ty, ownership.expr(e, True), "static", "pub ", span=span)]
        if _const_evaluable(e) and ty in (INT, FLOAT, BOOL, STR):
            ty = declared or ty
            if ty == STR:
                ctx.consts[name] = ConstInfo(rust, STR, True)
                return [ir.Const(rust, T("&", T("str")), e, "const", "pub ", span=span)]
            ctx.consts[name] = ConstInfo(rust, ty)
            return [ir.Const(rust, ty, lw.coerce(e, ty), "const", "pub ", span=span)]
        raise Unsupported("PY2RS032", f"module value {name} is not a literal", stmt)
    except Unsupported as exc:
        return [
            todo_item(
                ctx,
                "PY2RS032" if exc.code != "PY2RS032" else exc.code,
                stmt,
                exc.construct,
                "const",
            )
        ]


def _const_evaluable(e: ir.RExpr) -> bool:
    if isinstance(e, ir.Lit):
        return e.kind in ("int", "float", "bool", "str")
    if isinstance(e, ir.Path):
        return not e.borrowed
    if isinstance(e, ir.Bin):
        return e.op in "+-*" and _const_evaluable(e.left) and _const_evaluable(e.right)
    if isinstance(e, ir.Call) and isinstance(e.func, ir.Path) and e.func.path in CONST_FNS:
        return all(_const_evaluable(a) for a in e.args)
    if isinstance(e, (ir.Un, ir.Cast)):
        return _const_evaluable(e.operand)
    return False


def _mut_passed(ctx: Ctx, node: ast.AST) -> set[str]:
    """Names handed to a `&mut` parameter of a function in this module."""
    out: set[str] = set()
    for call in (
        n for n in ast.walk(node) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    ):
        assert isinstance(call.func, ast.Name)
        sig = ctx.sigs.get(call.func.id)
        if sig is None:
            continue
        plain = [p for p in sig.params if p.kind == "pos"]
        by_name = {p.name: p for p in sig.params}
        pairs = list(zip(call.args, plain, strict=False)) + [
            (k.value, by_name[k.arg]) for k in call.keywords if k.arg in by_name
        ]
        for value, param in pairs:
            while isinstance(value, (ast.Subscript, ast.Attribute)):
                value = value.value
            if param.conv == "&mut" and isinstance(value, ast.Name):
                out.add(value.id)
    return out


def propagate_mut(ctx: Ctx, deferred: list[Deferred]) -> None:
    """A value passed on to a `&mut` parameter must itself be mutable (a fixpoint over the call graph)."""
    changed = True
    while changed:
        changed = False
        for d in deferred:
            ana = d.ana
            new = _mut_passed(ctx, d.node) - ana.method_mut
            if not new:
                continue
            ana.method_mut |= new
            ana.mutated |= new
            for p in d.sig.params:
                if p.name in new and p.kind in ("pos", "kwonly"):
                    p.conv = convention(ctx, p.name, p.ty, ana)
                    p.mutable = p.name in ana.mutated and not p.conv
            changed = True


# -- the module ---------------------------------------------------------------------------
def register_model_bases(ctx: Ctx, tree: ast.Module) -> None:
    """Imports listed in `model_bases` behave like local Pydantic base classes with that config."""
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom):
            continue
        for a in node.names:
            options = ctx.cfg.model_bases.get(f"{'.' * node.level}{node.module or ''}.{a.name}")
            if options is not None:
                local = a.asname or a.name
                keywords = [ast.keyword(arg=k, value=ast.Constant(v)) for k, v in options.items()]
                config = ast.Call(func=ast.Name(id="ConfigDict"), args=[], keywords=keywords)
                assign = ast.Assign(targets=[ast.Name(id="model_config")], value=config)
                fake = ast.ClassDef(
                    name=a.name,
                    bases=[],
                    keywords=[],
                    body=[assign],
                    decorator_list=[],
                    type_params=[],
                )
                ctx.models[local] = ModelInfo(a.name, config=read_config(fake, None))


def build_module(tree: ast.Module, ctx: Ctx, mapper: TypeMapper) -> Build:
    stats: Counter[str] = Counter()
    module = ir.Module()
    module.doc, body = docstring(tree.body)
    module.uses = ctx.uses
    register_model_bases(ctx, tree)
    for stmt in tree.body:
        if isinstance(stmt, ast.ClassDef):
            register_class(ctx, stmt)
    slots: list[ir.Item | Deferred] = []
    for fn in (n for n in tree.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)):
        params = {a.arg for a in [*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs]}
        found = analyze(fn, params)
        ctx.mutated_globals |= (found.method_mut | found.attr_mut) - params
    test_module = ctx.cfg.tests and is_test_module(tree, ctx.col.file)
    if not test_module:
        body = _split_script(tree, body)
    prev = body[0].lineno - 1 if body else 0
    for stmt in body:
        comments = ctx.take_comments(prev, stmt.lineno)
        prev = stmt.end_lineno or stmt.lineno
        if comments:
            slots.append(ir.CommentItem(comments))
        start = ctx.col.mark()
        name = getattr(stmt, "name", "<module>")
        deep = ast_depth(stmt)
        if deep > ctx.cfg.max_depth:
            slots.append(
                todo_item(
                    ctx, "PY2RS050", stmt, f"nesting depth {deep} exceeds {ctx.cfg.max_depth}"
                )
            )
            continue
        if test_module and (is_test_function(stmt) or is_test_class(stmt) or _is_fixture(stmt)):
            continue  # lowered by tests.lower_tests into `mod tests`
        try:
            with ctx.col.enclosing(name):
                slots += _top(ctx, mapper, stmt, stats, start)
        except Exception as exc:
            slots.append(todo_item(ctx, "PY2RS002", stmt, f"{type(exc).__name__}: {exc}"[:120]))
    propagate_mut(ctx, [s for s in slots if isinstance(s, Deferred)])
    seeds = ctx.project.index.catchable if ctx.project is not None else None
    escapes, propagates = analyze_raises(tree, ctx, seeds)  # which functions return Result
    for slot in slots:
        if isinstance(slot, Deferred):
            slot.sig.fallible = bool(escapes.get(slot.node.name))
            slot.sig.raises = frozenset(escapes.get(slot.node.name, ()))
            slot.sig.propagates = frozenset(propagates.get(slot.node.name, ()))
    for slot in slots:
        if not isinstance(slot, Deferred):
            module.items.append(slot)
            continue
        before = ctx.col.mark()
        with ctx.col.enclosing(slot.node.name):
            lowered = lower_function(ctx, mapper, slot.node, slot.sig, slot.ana)
        if slot.node.name == SCRIPT_FN:
            _run_stubs(ctx, lowered)
        module.items += [*mapper.flush(), *lowered]
        if ctx.col.clean_since(before) and slot.todos_sig == 0:
            stats["functions_clean"] += 1
    if ctx.cfg.tests:
        with ctx.col.enclosing("tests"):
            result = lower_tests(ctx, mapper, tree, ctx.col.file, test_module)
        ctx.tests = result.entries
        if result.items:
            cfg_test = ir.Attribute("cfg", [("test", None)])
            module.items.append(ir.ModItem("tests", result.items, [cfg_test], ["use super::*;"]))
    return Build(module, stats)


SCRIPT_FN = "py2rs_module_init"  # the statements Python runs at import time
MAIN_FN = "py2rs_main_block"  # the `if __name__ == "__main__":` block


def _is_definition(stmt: ast.stmt) -> bool:
    if isinstance(stmt, ast.Import | ast.ImportFrom | ast.ClassDef | ast.TypeAlias):
        return True
    if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef):
        return True
    if isinstance(stmt, ast.Expr):
        return isinstance(stmt.value, ast.Constant)  # docstrings and bare literals
    if isinstance(stmt, ast.Assign):
        return len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name)
    return (
        isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and bool(stmt.value)
    )


def _is_main_block(stmt: ast.stmt) -> bool:
    if not isinstance(stmt, ast.If) or stmt.orelse:
        return False
    t = stmt.test
    return (
        isinstance(t, ast.Compare)
        and isinstance(t.left, ast.Name)
        and t.left.id == "__name__"
        and len(t.ops) == 1
        and isinstance(t.ops[0], ast.Eq)
        and isinstance(t.comparators[0], ast.Constant)
        and t.comparators[0].value == "__main__"
    )


class _AsyncRun(ast.NodeTransformer):
    """`asyncio.run(coro)` at the top level of a script is an `await` in its async entry point."""

    found = False

    def visit_Call(self, node: ast.Call) -> ast.AST:
        self.generic_visit(node)
        if dotted(node.func) == "asyncio.run" and len(node.args) == 1 and not node.keywords:
            self.found = True
            return ast.copy_location(ast.Await(value=node.args[0]), node)
        return node


def _synthetic(name: str, stmts: list[ast.stmt]) -> ast.FunctionDef | ast.AsyncFunctionDef:
    rewrite = _AsyncRun()
    stmts = [rewrite.visit(s) for s in stmts]
    make = ast.AsyncFunctionDef if rewrite.found else ast.FunctionDef
    fn = make(
        name=name,
        args=ast.arguments(posonlyargs=[], args=[], kwonlyargs=[], kw_defaults=[], defaults=[]),
        body=stmts,
        decorator_list=[],
        returns=ast.Constant(None),
        type_params=[],
    )
    ast.copy_location(fn, stmts[0])
    return ast.fix_missing_locations(fn)


def _split_script(tree: ast.Module, body: list[ast.stmt]) -> list[ast.stmt]:
    """Module-level statements that are not definitions run at import time in Python. Rust has no
    such thing, so they become two entry points the caller runs: `py2rs_module_init` and, for the
    `if __name__ == "__main__":` block, `py2rs_main_block`."""
    keep: list[ast.stmt] = []
    init: list[ast.stmt] = []
    main: list[ast.stmt] = []
    for stmt in body:
        if _is_main_block(stmt):
            assert isinstance(stmt, ast.If)
            main += stmt.body
        elif _is_definition(stmt):
            keep.append(stmt)
        else:
            init.append(stmt)
    entries = [(SCRIPT_FN, init), (MAIN_FN, main)]
    keep += [_synthetic(name, stmts) for name, stmts in entries if stmts]
    tree.body = keep
    return keep


def _run_stubs(ctx: Ctx, lowered: list[ir.Item]) -> None:
    """Module values that could not be translated are TODO stubs; calling them from the module
    entry point makes sure the TODO is reached when the module is run."""
    calls = [
        ir.ExprS(ir.Call(func=ir.Path(path=f"py2rs_todo_{name}"), args=[], ty=ir.UNIT))
        for name in ctx.module_stubs
    ]
    for item in lowered:
        if isinstance(item, ir.Function):
            item.body = [*calls, *item.body]


def _is_fixture(stmt: ast.stmt) -> bool:
    return isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef) and is_fixture(stmt)


def _top(
    ctx: Ctx, mapper: TypeMapper, stmt: ast.stmt, stats: Counter[str], start: tuple[int, int]
) -> list[ir.Item | Deferred]:
    if isinstance(stmt, (ast.Import, ast.ImportFrom)):
        return [*lower_import(ctx, stmt)]
    if isinstance(stmt, ast.ClassDef):
        res = lower_class(ctx, mapper, stmt)
        stats["functions_total"] += res.methods
        if res.is_model:
            stats["models_total"] += 1
            clean = ctx.col.clean_since(start)
            stats["models_clean"] += clean
            if stmt.name in ctx.models:
                ctx.models[stmt.name].dirty = not clean
        return [*res.items]
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
        stats["functions_total"] += 1
        try:
            ana = analyze(
                stmt,
                {a.arg for a in stmt.args.posonlyargs + stmt.args.args + stmt.args.kwonlyargs}
                | {a.arg for a in (stmt.args.vararg, stmt.args.kwarg) if a},
            )
            sig = build_sig(ctx, mapper, stmt, ana)
        except Unsupported as exc:
            return [todo_item(ctx, exc.code, exc.node or stmt, exc.construct)]
        if stmt.name not in (SCRIPT_FN, MAIN_FN):  # entry points are not importable names
            ctx.sigs[stmt.name] = sig
        return [
            *mapper.flush(),
            Deferred(stmt, sig, ana, start[0], int(not ctx.col.clean_since(start))),
        ]
    if isinstance(stmt, ast.TypeAlias):
        return _alias(ctx, mapper, stmt.name.id, stmt.value, stmt)
    if (
        isinstance(stmt, ast.Assign)
        and len(stmt.targets) == 1
        and isinstance(stmt.targets[0], ast.Name)
    ):
        return _assign(ctx, mapper, stmt.targets[0].id, None, stmt.value, stmt, stats, start)
    if (
        isinstance(stmt, ast.AnnAssign)
        and isinstance(stmt.target, ast.Name)
        and stmt.value is not None
    ):
        if dotted(stmt.annotation).split(".")[-1] == "TypeAlias":
            return _alias(ctx, mapper, stmt.target.id, stmt.value, stmt)
        return _assign(ctx, mapper, stmt.target.id, stmt.annotation, stmt.value, stmt, stats, start)
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
        return []
    what = (
        "if __name__ == '__main__'"
        if _is_main_guard(stmt)
        else f"module-level {type(stmt).__name__}"
    )
    return [todo_item(ctx, "PY2RS003", stmt, what)]


def _is_main_guard(stmt: ast.stmt) -> bool:
    return (
        isinstance(stmt, ast.If)
        and isinstance(stmt.test, ast.Compare)
        and "__name__" in ast.unparse(stmt.test)
    )


def _assign(
    ctx: Ctx,
    mapper: TypeMapper,
    name: str,
    ann: ast.expr | None,
    value: ast.expr,
    stmt: ast.stmt,
    stats: Counter[str],
    start: tuple[int, int],
) -> list[ir.Item | Deferred]:
    if name == "__all__":
        return []
    if isinstance(value, ast.Call) and dotted(value.func).split(".")[-1] in LOGGER_FACTORIES:
        ctx.loggers.add(
            name
        )  # `logger = logging.getLogger(...)`: logger calls become tracing macros
        return []
    if isinstance(value, ast.Call) and dotted(value.func).split(".")[-1] == "NewType":
        assert isinstance(stmt, ast.Assign)
        items = lower_newtype(ctx, mapper, stmt)
        stats["models_total"] += 1
        stats["models_clean"] += ctx.col.clean_since(start)
        return [*items]
    if ann is None and looks_like_type(ctx, value):
        return _alias(ctx, mapper, name, value, stmt)
    items = lower_const(ctx, mapper, name, ann, value, stmt)
    ctx.module_stubs += [
        "".join(c if c.isalnum() else "_" for c in i.marker.split()[1])
        for i in items
        if isinstance(i, ir.TodoItem)
    ]
    return [*items]


def _alias(
    ctx: Ctx, mapper: TypeMapper, name: str, value: ast.expr, stmt: ast.stmt
) -> list[ir.Item | Deferred]:
    ty, meta = mapper.map_meta(value, name)
    ctx.aliases[name] = ty
    items: list[ir.Item | Deferred] = [*mapper.flush()]
    if meta:
        ctx.alias_meta[name] = meta
        for m in meta:
            if not enforceable_meta(m):
                what = f"{name}: annotation metadata {ast.unparse(m)} is not translated"
                items.append(todo_item(ctx, "PY2RS018", stmt, what, "config"))
    if ty.name != camel(name):  # `Mode = Literal[...]` already generated an enum called Mode
        items.append(ir.TypeAlias(camel(name), ty, span=ir.span_of(stmt, ctx.col.file)))
    return items
