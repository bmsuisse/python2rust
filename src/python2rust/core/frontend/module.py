"""Module-level translation: imports, aliases, constants, classes and functions in source order."""

from __future__ import annotations

import ast
import copy
from collections import Counter
from contextlib import suppress
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter

from ..ir import nodes as ir
from ..ir.rtypes import BOOL, FLOAT, INT, STR, T, peel
from ..ir.types import TypeMapper, dotted
from ..lower import fastapi as fastapi_lower
from ..lower.calls import CallLowerer
from ..lower.classes import DeferredImpl, lower_impl
from ..lower.context import CONSUMED_MODULES, ConstInfo, Ctx, FuncSig, ModelInfo
from ..lower.funcs import build_sig, convention, docstring, lower_function, todo_item
from ..lower.lowerer import Unsupported
from ..lower.models import lower_class, lower_newtype, register_class
from ..lower.testing import is_fixture, is_test_class, is_test_function, is_test_module, lower_tests
from ..lower.traits import DeferredTrait, lower_trait_def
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
    not_clean: tuple[str, ...] = ()  # Rust names of the items counted not clean


def looks_like_type(ctx: Ctx, node: ast.expr) -> bool:
    if isinstance(node, ast.Name):
        return (
            node.id in SIMPLE_TYPES
            or node.id in ctx.models
            or node.id in ctx.traits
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


_PACKAGE_HINTS: dict[str, str] = {
    "yaml": "Map to `serde_yml` (or `serde_yaml`) for YAML parsing/serialization.",
    "tomllib": "Map to `toml` crate for TOML parsing.",
    "tomli": "Map to `toml` crate for TOML parsing.",
    "csv": "Map to `csv` crate for CSV reading/writing.",
    "redis": "Map to `redis` crate for Redis/Valkey clients.",
    "aioredis": "Map to `redis` crate (tokio-comp feature) for async Redis/Valkey.",
    "psycopg": "Map to `sqlx` (postgres feature) for async/sync PostgreSQL.",
    "psycopg2": "Map to `sqlx` (postgres feature) for PostgreSQL.",
    "asyncpg": "Map to `sqlx` (postgres feature) for async PostgreSQL.",
    "aiosqlite": "Map to `sqlx` (sqlite feature) or `rusqlite` for SQLite.",
    "aiomysql": "Map to `sqlx` (mysql feature) for async MySQL.",
    "sqlalchemy": "Map to `sqlx` (or `sea-orm`) for SQL queries; ORM 2.0 `DeclarativeBase` / `Mapped[T]` models translate directly.",
    "sqlmodel": "Map to `sqlx::FromRow` + `serde` structs; `SQLModel` table classes translate directly.",
    "duckdb": "Map to `duckdb` Rust crate (`bundled` feature) for in-process analytical SQL.",
    "alembic": "Map to `sqlx migrate` for SQL schema migrations.",
    "jwt": "Map to `jsonwebtoken` crate for JWT encode/decode.",
    "click": "Map to `clap` (derive feature) for CLI parsing.",
    "typer": "Map to `clap` (derive feature) for CLI parsing.",
    "tempfile": "Map to `tempfile` crate for temporary files/directories.",
    "zlib": "Map to `flate2` crate for zlib/gzip compression.",
    "gzip": "Map to `flate2` crate for gzip compression.",
    "lxml": "Map to `quick-xml` crate for XML parsing.",
    "sqlite3": "Map to `rusqlite` (or `sqlx` sqlite) for SQLite.",
    "aiohttp": "Map to `reqwest` (async HTTP client) or `axum` (HTTP server).",
    "aiofiles": "Map to `tokio::fs` for async file I/O.",
    "aiopath": "Map to `tokio::fs` + `std::path::PathBuf` for async path operations.",
    "aioboto3": "Map to `aws-sdk-*` crates for async AWS clients.",
    "aiokafka": "Map to `rdkafka` for async Kafka.",
    "aioitertools": "Map to `futures::stream` for async iterators.",
    "flask": "Map to `axum` for HTTP routing.",
    "uvicorn": "Not needed in Rust: `axum` + `tokio` embeds the async HTTP server directly.",
    "gunicorn": "Not needed in Rust: `tokio` handles concurrency directly inside the binary.",
    "dotenv": "Map to `dotenvy` for loading `.env` files.",
    "pydantic_settings": "Map to native Rust structs with `envy`, `figment`, or `std::env::var`.",
    "langchain": "Map to `rig-core` (Rig) for Rust LLM agents, tools, and RAG pipelines.",
    "langchain_core": "Map to `rig-core` (Rig) for Rust LLM chains, prompts, and runnables.",
    "langchain_openai": "Map to `rig-core` (Rig) OpenAI provider.",
    "pydantic_ai": "Map to `rig-core` (Rig) + `serde` for typed Rust LLM agents and structured outputs.",
    "openai": "Map to `rig-core` or `async-openai` for OpenAI API calls.",
    "rich": "Map to `fast-rich` (or `indicatif` / `console`) for rich terminal output.",
    "docling": "Map to `docling` (`docling.rs`) for native Rust document conversion.",
    "jinja2": "Map to `minijinja` for Jinja2-compatible templates.",
    "tqdm": "Map to `indicatif` for terminal progress bars.",
    "tenacity": "Map to `backon` for async/sync retry and backoff policies.",
    "cachetools": "Map to `moka` for concurrent TTL/LRU caches.",
    "unicodedata": "Map to `unicode-normalization` for Unicode NFC/NFD/NFKC/NFKD.",
    "cryptography": "Map to `ring` or RustCrypto (`aes-gcm`, `sha2`, `ed25519-dalek`).",
    "bs4": "Map to `scraper` for HTML parsing and CSS selectors.",
    "PIL": "Map to `image` crate for image processing.",
    "paramiko": "Map to `russh` for async SSH/SFTP.",
    "pyarrow": "Map to `arrow` / `parquet` crates for columnar data.",
}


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
            module in ("sqlalchemy.orm", "sqlalchemy")
            and name in ("DeclarativeBase", "Mapped", "mapped_column")
        ) or (module == "sqlmodel" and name in ("SQLModel", "Field")):
            continue
        if module == "psycopg.rows" and name in (
            "dict_row",
            "tuple_row",
            "class_row",
            "namedtuple_row",
            "scalar_row",
            "args_row",
            "kw_row",
            "",
        ):
            continue
        if module == "psycopg.errors" and name:
            ctx.exceptions[local] = "RuntimeError"
            continue
        if module == "asyncio" and name in ("CancelledError", "TimeoutError"):
            ctx.exceptions[local] = "RuntimeError"
            continue
        if fastapi_lower.is_fastapi_import(module, name):
            continue
        if (
            name or module.split(".")[-1]
        ) in ctx.cfg.type_map:  # datetime, uuid, decimal, pathlib: mapped types
            ctx.imports[local] = full if name else module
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
            hint = _PACKAGE_HINTS.get(root)
            ctx.col.diag(
                "PY2RS010",
                node,
                f"import {full} is not mapped",
                construct=f"import {full}",
                hint=hint,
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
    is_bare_final = (
        ann is not None
        and isinstance(ann, (ast.Name, ast.Attribute))
        and dotted(ann).split(".")[-1] == "Final"
    )
    declared = mapper.map(ann, rust) if ann is not None and not is_bare_final else None
    try:
        if (
            not lw.shared
            and isinstance(value, (ast.List, ast.Tuple))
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
        if ty.known and lw.shared and lw.mutable_ty(ty):
            # a Python object at module level: one handle for the whole program (one thread)
            stored, init = lw.store_ty(ty), ownership.expr(e, True)
            if ctx.cfg.shared == "arc":
                ctx.consts[name] = ConstInfo(f"(&*{rust}).clone()", stored, False)
                return [ir.Const(rust, stored, init, "static", "pub ", span=span)]
            ctx.consts[name] = ConstInfo(f"{rust}.with(rt::Shared::clone)", stored, False)
            return [ir.Const(rust, stored, init, "thread_static", "pub ", span=span)]
        if ty.known and not (_const_evaluable(e) and ty in (INT, FLOAT, BOOL, STR)):
            if name in ctx.mutated_globals:
                raise Unsupported(
                    "PY2RS032", f"module value {name} is mutated by functions (shared state)", stmt
                )
            ctx.consts[name] = ConstInfo(f"&*{rust}", ty, True)  # computed once, on first use
            return [ir.Const(rust, ty, ownership.expr(e, True), "static", "pub ", span=span)]
        if _const_evaluable(e) and ty in (INT, FLOAT, BOOL, STR):
            ty = declared or ty
            lit_val: int | float | str | bool | None = None
            if isinstance(e, ir.Lit) and isinstance(e.value, (int, float, str, bool)):
                lit_val = e.value
            elif (
                isinstance(e, ir.Un)
                and e.op == "-"
                and isinstance(e.operand, ir.Lit)
                and isinstance(e.operand.value, (int, float))
                and not isinstance(e.operand.value, bool)
            ):
                lit_val = -e.operand.value
            if ty == STR:
                ctx.consts[name] = ConstInfo(rust, STR, True, literal=lit_val)
                return [ir.Const(rust, T("&", T("str")), e, "const", "pub ", span=span)]
            ctx.consts[name] = ConstInfo(rust, ty, literal=lit_val)
            return [ir.Const(rust, ty, lw.coerce(e, ty), "const", "pub ", span=span)]
        raise Unsupported("PY2RS032", f"module value {name} is not a literal", stmt)
    except Unsupported as exc:
        code = "PY2RS032" if exc.code != "PY2RS032" else exc.code
        fallback = declared
        if fallback is None and isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
            model = ctx.models.get(value.func.id)
            if model is not None:
                fallback = T(model.rust)
        if (
            fallback is not None
            and fallback.known
            and "Py2rsUnmapped_" not in fallback.rust()
            and fallback.name not in ("Iter", "Fn", "Future")
            and ((lw.shared and lw.mutable_ty(fallback)) or name not in ctx.mutated_globals)
        ):
            marker = ctx.col.todo(code, stmt, exc.construct, kind="const")
            ctx.status[name] = ctx.status_mod[name] = False
            todo_expr = ir.TodoX(marker=marker, ty=fallback)
            if lw.shared and lw.mutable_ty(fallback):
                stored = lw.store_ty(fallback)
                if ctx.cfg.shared == "arc":
                    ctx.consts[name] = ConstInfo(f"(&*{rust}).clone()", stored, False)
                    return [ir.Const(rust, stored, todo_expr, "static", "pub ", span=span)]
                ctx.consts[name] = ConstInfo(f"{rust}.with(rt::Shared::clone)", stored, False)
                return [ir.Const(rust, stored, todo_expr, "thread_static", "pub ", span=span)]
            ctx.consts[name] = ConstInfo(f"&*{rust}", fallback, True)
            return [ir.Const(rust, fallback, todo_expr, "static", "pub ", span=span)]
        return [todo_item(ctx, code, stmt, exc.construct, "const")]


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


def _mut_method_receivers(ctx: Ctx, node: ast.AST) -> set[str]:
    """Names on which a mutating user method (`&mut self`) is called."""
    mut_names = {
        m.name for model in ctx.models.values() for m in model.methods.values() if m.mutates_self
    }
    if not mut_names:
        return set()
    out: set[str] = set()
    for call in (
        n for n in ast.walk(node) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
    ):
        assert isinstance(call.func, ast.Attribute)
        if call.func.attr in mut_names:
            val = call.func.value
            while isinstance(val, (ast.Subscript, ast.Attribute)):
                val = val.value
            if isinstance(val, ast.Name):
                out.add(val.id)
    return out


def propagate_mut(
    ctx: Ctx, deferred: list[Deferred], impls: list[DeferredImpl] | None = None
) -> None:
    """A value passed on to a `&mut` parameter or mutating method must itself be mutable."""
    all_targets = [(d.node, d.sig, d.ana) for d in deferred]
    for impl in impls or []:
        all_targets.extend((dm.node, dm.sig, dm.ana) for dm in impl.methods)
    changed = True
    while changed:
        changed = False
        for node, sig, ana in all_targets:
            new_param = _mut_passed(ctx, node) - ana.method_mut
            new_recv = _mut_method_receivers(ctx, node) - ana.attr_mut
            if not new_param and not new_recv:
                continue
            ana.method_mut |= new_param
            ana.attr_mut |= new_recv
            ana.mutated |= new_param | new_recv
            touched = new_param | new_recv
            for p in sig.params:
                if p.name in touched and p.kind in ("pos", "kwonly"):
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
    fastapi_lower.register_fastapi(ctx, tree)
    for stmt in tree.body:
        if isinstance(stmt, ast.ClassDef):
            register_class(ctx, stmt)
    slots: list[ir.Item | Deferred | DeferredImpl | DeferredTrait] = []
    test_module = ctx.cfg.tests and is_test_module(tree, ctx.col.file)
    script = Script(list(body))
    if not test_module:
        script = _split_script(tree, body, ctx)
        body = script.keep
        ctx.volatile, ctx.async_entry = script.volatile, script.async_entry
    probes = [n for n in tree.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]
    if script.stmts:
        probes.append(_synthetic("py2rs_probe", [copy.deepcopy(st) for st in script.stmts], True))
    for fn in probes:  # module values that functions or the import-time script change in place
        params = {a.arg for a in [*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs]}
        found = analyze(fn, params)
        ctx.mutated_globals |= (found.method_mut | found.attr_mut) - params
    prev = body[0].lineno - 1 if body else 0
    for stmt in body:
        comments = ctx.take_comments(prev, stmt.lineno)
        prev = stmt.end_lineno or stmt.lineno
        if comments:
            slots.append(ir.CommentItem(comments))
        start = ctx.col.mark()
        name = getattr(stmt, "name", "<module>")
        if not isinstance(name, str):  # `type X = ...` keeps its name in a Name node
            name = getattr(name, "id", "<module>")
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
    entry = _run_function(ctx, script, stats)
    if entry is not None:
        slots += _top(ctx, mapper, entry, stats, ctx.col.mark())
        stats["functions_total"] -= 1  # the run function is generated, not translated source
        tree.body.append(entry)
    propagate_mut(
        ctx,
        [s for s in slots if isinstance(s, Deferred)],
        [s for s in slots if isinstance(s, DeferredImpl)],
    )
    seeds = ctx.project.index.catchable if ctx.project is not None else None
    escapes, propagates = analyze_raises(tree, ctx, seeds)  # which functions return Result
    for slot in slots:
        if isinstance(slot, Deferred):
            slot.sig.fallible = bool(escapes.get(slot.node.name))
            slot.sig.raises = frozenset(escapes.get(slot.node.name, ()))
            slot.sig.propagates = frozenset(propagates.get(slot.node.name, ()))
        elif isinstance(slot, DeferredImpl):
            for dm in slot.methods:
                key = f"{dm.cls_name}.{dm.node.name}"
                dm.sig.fallible = bool(escapes.get(key))
                dm.sig.raises = frozenset(escapes.get(key, ()))
                dm.sig.propagates = frozenset(propagates.get(key, ()))
        elif isinstance(slot, DeferredTrait):
            for dt in slot.methods:
                key = f"{dt.cls_name}.{dt.node.name}"
                dt.sig.fallible = bool(escapes.get(key))
                dt.sig.raises = frozenset(escapes.get(key, ()))
                dt.sig.propagates = frozenset(propagates.get(key, ()))
    functions: set[str] = set()
    for slot in slots:
        if isinstance(slot, DeferredTrait):
            before = ctx.col.mark()
            lowered_trait = lower_trait_def(ctx, mapper, slot)
            module.items += [*mapper.flush(), *lowered_trait]
            if not ctx.col.clean_since(before):
                ctx.status[slot.cls_name] = False
                if not ctx.col.clean_since(before, modulo_int_range=True):
                    ctx.status_mod[slot.cls_name] = False
            continue
        if isinstance(slot, DeferredImpl):
            before = ctx.col.mark()
            lowered_impl = lower_impl(ctx, mapper, slot)
            module.items += [*mapper.flush(), *lowered_impl]
            if not ctx.col.clean_since(before):
                ctx.status[slot.cls_name] = False
                if not ctx.col.clean_since(before, modulo_int_range=True):
                    ctx.status_mod[slot.cls_name] = False
            continue
        if not isinstance(slot, Deferred):
            module.items.append(slot)
            continue
        before = ctx.col.mark()
        with ctx.col.enclosing(slot.node.name):
            lowered = lower_function(ctx, mapper, slot.node, slot.sig, slot.ana)
        module.items += [*mapper.flush(), *lowered]
        if slot.node.name == SCRIPT_FN:
            calls = [
                ir.ExprS(ir.Call(func=ir.Path(path=path), args=[], ty=ir.UNIT))
                for path in _dependency_inits(ctx)
            ]
            for item in lowered:  # imported modules run first, like Python's import
                if isinstance(item, ir.Function) and item.name == SCRIPT_FN:
                    item.body = [*calls, *item.body]
            module.items += _entry_items(ctx, slot.sig)
            continue
        functions.add(slot.node.name)
        ctx.set_status(slot.node.name, before, slot.todos_sig == 0)
    if ctx.routes:
        module.items.append(fastapi_lower.route_table_comment(ctx.routes))
    if ctx.cfg.tests:
        with ctx.col.enclosing("tests"):
            result = lower_tests(ctx, mapper, tree, ctx.col.file, test_module)
        ctx.tests = result.entries
        if result.items:
            cfg_test = ir.Attribute("cfg", [("test", None)])
            module.items.append(ir.ModItem("tests", result.items, [cfg_test], ["use super::*;"]))
    first_async = next((n for n in tree.body if isinstance(n, ast.AsyncFunctionDef)), None)
    if first_async is not None and ctx.cfg.shared == "rc":
        ctx.col.diag(
            "PY2RS060",
            first_async,
            "async code: handles are Rc; use shared = 'arc' if the runtime needs Send futures",
            severity="info",
            construct="shared",
        )
    _mark_recursion_drift(ctx, tree, functions)
    dirty = _count_clean(ctx, tree, stats, functions)
    stats["functions_clean_if_init_run"] = stats["functions_clean"]
    stats["models_clean_if_init_run"] = stats["models_clean"]
    cells = any(kind == "cell" for kind, *_ in ctx.value_steps.values())
    if script.effects or cells:
        stats["module_init_effects"] = 1
        if not ctx.cfg.assume_module_init:
            ctx.col.diag(
                "PY2RS058",
                script.first_effect,
                "statements and values computed at import time run in py2rs_module_init()",
                severity="info",
                construct="module init",
            )
            stats["functions_clean"] = stats["models_clean"] = 0
            stats["models_clean_modulo_int_range"] = 0
            dirty = {*ctx.status}
    return Build(module, stats, tuple(sorted(_rust_name(ctx, n) for n in dirty)))


def _rust_name(ctx: Ctx, name: str) -> str:
    if name in ctx.sigs:
        return ctx.sigs[name].rust
    if name in ctx.models:
        return ctx.models[name].rust
    if name in ctx.traits:
        return ctx.traits[name].rust
    return const_name(name) if name.isupper() else camel(name)


def _run_function(
    ctx: Ctx, script: Script, stats: Counter[str]
) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    """The synthetic `py2rs_run(py2rs_main)`: import-time statements and module value markers,
    in source order."""
    steps = [
        (line, ast.Expr(ast.Call(ast.Name(VALUE_MARKER, ast.Load()), [ast.Constant(name)], [])))
        for name, (kind, _, line) in ctx.value_steps.items()
        if kind in ("cell", "stub")
    ]
    ordered = sorted([*((st.lineno, st) for st in script.stmts), *steps], key=lambda pair: pair[0])
    if not ordered and not _dependency_inits(ctx):
        return None
    if not ordered:  # only imported modules to initialise
        ordered = [(1, ast.Pass(lineno=1, col_offset=0, end_lineno=1, end_col_offset=0))]
    nodes = []
    for line, st in ordered:
        st.lineno = st.end_lineno = line if isinstance(st, ast.Expr) else st.lineno
        nodes.append(st)
    return _synthetic(SCRIPT_FN, nodes, True)


def _dependency_inits(ctx: Ctx) -> list[str]:
    """Rust paths of the `py2rs_module_init` of the imported project modules that have one, in the
    order Python imports them."""
    if ctx.project is None:
        return []
    index = ctx.project.index
    return [
        f"{index.rust_path(dep)}::py2rs_module_init"
        for dep in ctx.init_deps
        if dep != ctx.project.module and dep in index.modules and index.modules[dep].has_init
    ]


def _mark_recursion_drift(ctx: Ctx, tree: ast.Module, functions: set[str]) -> None:
    nodes = {
        n.name: n
        for n in tree.body
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name in functions
    }
    graph = TopologicalSorter(
        {
            name: {
                call.func.id
                for call in ast.walk(node)
                if isinstance(call, ast.Call)
                and isinstance(call.func, ast.Name)
                and call.func.id in nodes
            }
            for name, node in nodes.items()
        }
    )
    with suppress(CycleError):
        graph.prepare()  # acyclic functions can still be removed
    remaining = set(nodes)
    while ready := graph.get_ready():
        remaining.difference_update(ready)
        graph.done(*ready)
    for name in sorted(remaining):
        with ctx.col.enclosing(name):
            ctx.col.drift("PY2RS061", nodes[name], "recursive calls")
        ctx.status[name] = ctx.status_mod[name] = False


def _count_clean(ctx: Ctx, tree: ast.Module, stats: Counter[str], functions: set[str]) -> set[str]:
    """clean = no TODO or unenforced behaviour of its own, and no reference to a symbol that has
    one (transitively; cycle-safe): its translation is only as good as what it uses."""
    refs: dict[str, set[str]] = {}
    for node in tree.body:
        name = getattr(node, "name", None) or (
            node.targets[0].id
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
            else node.target.id
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
            else None
        )
        if name in ctx.status:
            used = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            refs[name] = (used | _string_names(node)) & set(ctx.status) - {name}

    def spread(status: dict[str, bool]) -> set[str]:
        dirty = {n for n, clean in status.items() if not clean}
        changed = True
        while changed:
            changed = False
            for name, uses in refs.items():
                if name not in dirty and uses & dirty:
                    dirty.add(name)
                    changed = True
        return dirty

    strict, modulo = spread(ctx.status), spread(ctx.status_mod)
    stats["functions_clean"] += len(functions - modulo)  # int ranges only concern model input
    stats["models_clean"] += len(ctx.model_names - strict)
    stats["models_clean_modulo_int_range"] += len(ctx.model_names - modulo)
    for name in ctx.model_names & set(ctx.models):
        ctx.models[name].dirty = name in modulo
    return (
        (functions & modulo)
        | (ctx.model_names & strict)
        | {n for n in modulo | strict if n not in functions and n not in ctx.model_names}
    )


def _string_names(node: ast.AST) -> set[str]:
    """Identifiers inside string annotations (`"Span"`)."""
    out: set[str] = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.isidentifier():
            out.add(n.value)
    return out


SCRIPT_FN = "py2rs_run"  # the import-time statements of a module, in source order
VALUE_MARKER = "__py2rs_value__"  # `__py2rs_value__("NAME")`: where a module value is assigned
MAIN_FLAG = "py2rs_main"  # parameter of the run function: true for `python module.py`
PURE_CALLS = {
    "len", "str", "int", "float", "bool", "list", "dict", "set", "tuple", "frozenset", "sorted",
    "min", "max", "sum", "abs", "range", "enumerate", "zip", "reversed", "any", "all", "round",
    "repr", "ord", "chr", "bytes", "isinstance",
}  # fmt: skip


@dataclass
class Script:
    keep: list[ast.stmt]  # definitions and module values, in order
    stmts: list[ast.stmt] = field(
        default_factory=list
    )  # run at import time (main guards rewritten)
    volatile: set[str] = field(default_factory=set)  # module names assigned more than once
    async_entry: bool = False  # the script calls asyncio.run(..)
    effects: bool = False  # statements other than the main guard run at import time
    first_effect: ast.stmt | None = None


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


def _synthetic(
    name: str, stmts: list[ast.stmt], main_flag: bool = False
) -> ast.FunctionDef | ast.AsyncFunctionDef:
    rewrite = _AsyncRun()
    stmts = [rewrite.visit(s) for s in stmts]
    make = ast.AsyncFunctionDef if rewrite.found else ast.FunctionDef
    flag = ast.arg(arg=MAIN_FLAG, annotation=ast.Name(id="bool", ctx=ast.Load()))
    fn = make(
        name=name,
        args=ast.arguments(
            posonlyargs=[],
            args=[flag] if main_flag else [],
            kwonlyargs=[],
            kw_defaults=[],
            defaults=[],
        ),
        body=stmts,
        decorator_list=[],
        returns=ast.Constant(None),
        type_params=[],
    )
    ast.copy_location(fn, stmts[0])
    return ast.fix_missing_locations(fn)


def _stored_names(stmts: list[ast.stmt], top: bool, counts: Counter[str], nested: set[str]) -> None:
    """Names a module-level statement assigns (nested: inside a loop, branch or with block)."""

    def names(t: ast.AST) -> list[str]:
        return [n.id for n in ast.walk(t) if isinstance(n, ast.Name)]

    for s in stmts:
        found: list[str] = []
        match s:
            case ast.Assign():
                found = [n for t in s.targets for n in names(t)]
            case ast.AnnAssign() if s.value is not None:
                found = names(s.target)
            case ast.AugAssign():
                found = names(s.target)
                nested.update(found)  # `x += 1` always changes an existing value
            case ast.For() | ast.AsyncFor():
                found = names(s.target)
        for n in found:
            counts[n] += 1
            if not top:
                nested.add(n)
        if isinstance(s, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            continue
        for block in ("body", "orelse", "finalbody"):
            inner = getattr(s, block, None)
            if isinstance(inner, list) and inner and isinstance(inner[0], ast.stmt):
                _stored_names(inner, False, counts, nested)
        for h in getattr(s, "handlers", []):
            _stored_names(h.body, False, counts, nested)


def _is_type_checking_block(stmt: ast.stmt) -> bool:
    if not isinstance(stmt, ast.If) or stmt.orelse:
        return False
    return dotted(stmt.test).split(".")[-1] == "TYPE_CHECKING"


def _split_script(tree: ast.Module, body: list[ast.stmt], ctx: Ctx) -> Script:
    """Module-level statements that are not definitions run at import time in Python. Rust has no
    such thing: they become `py2rs_run(main)` (in source order, with module values assigned where
    Python assigns them), run once through `py2rs_module_init()` or `py2rs_main()`."""
    script = Script([])
    for stmt in body:
        if _is_type_checking_block(stmt):
            continue
        if _is_main_block(stmt):
            assert isinstance(stmt, ast.If)
            guard = ast.If(test=ast.Name(id=MAIN_FLAG, ctx=ast.Load()), body=stmt.body, orelse=[])
            script.stmts.append(ast.copy_location(guard, stmt))
        elif _is_definition(stmt):
            script.keep.append(stmt)
        else:
            script.stmts.append(stmt)
            if not script.effects:
                script.effects, script.first_effect = True, stmt
    counts: Counter[str] = Counter()
    nested: set[str] = set()
    _stored_names(body, True, counts, nested)
    script.volatile = {n for n, c in counts.items() if c > 1} | nested
    script.async_entry = any(
        isinstance(n, ast.Call) and dotted(n.func) == "asyncio.run"
        for st in script.stmts
        for n in ast.walk(st)
    )
    tree.body = script.keep
    return script


def _effectful(ctx: Ctx, value: ast.expr) -> bool:
    """Does computing a module value run code with side effects (a call of a module function)?"""
    for n in ast.walk(value):
        if isinstance(n, ast.Call):
            name = dotted(n.func)
            if isinstance(n.func, ast.Name) and n.func.id in PURE_CALLS:
                continue
            if name in ctx.cfg.library_map or ctx.library_entry(name):
                continue
            if isinstance(n.func, ast.Name) and (n.func.id in ctx.models or n.func.id in ctx.enums):
                continue
            if isinstance(n.func, ast.Attribute):
                continue  # a method call on a value
            return True
    return False


def _entry_items(ctx: Ctx, sig: FuncSig) -> list[ir.Item]:
    """`py2rs_module_init()` and `py2rs_main()`: the idempotent entry points of the run function."""

    def run(main: bool) -> ir.RExpr:
        call: ir.RExpr = ir.Call(
            func=ir.Path(path=SCRIPT_FN), args=[ir.lit("bool", main, BOOL)], ty=ir.UNIT
        )
        if sig.is_async:
            call = ir.AwaitX(operand=call, ty=ir.UNIT)
        if sig.fallible:
            call = ir.Call(func=ir.Path(path="rt::or_panic"), args=[call], ty=ir.UNIT)
        return call

    items: list[ir.Item] = []
    if sig.is_async:  # no idempotence guard: a Once cannot wrap an async block
        for name, main in (("py2rs_module_init", False), ("py2rs_main", True)):
            items.append(ir.Function(name, [], ir.UNIT, [ir.ExprS(run(main))], is_async=True))
        return items
    items.append(
        ir.Const(
            "PY2RS_INIT",
            T("rt::ModuleInit"),
            ir.Path(path="rt::ModuleInit::new()"),
            "static_plain",
            "",
        )
    )
    for name, helper, main in (
        ("py2rs_module_init", "module_init", False),
        ("py2rs_main", "module_main", True),
    ):
        guarded = ir.Call(
            func=ir.Path(path=f"rt::{helper}"),
            args=[
                ir.Ref(operand=ir.Path(path="PY2RS_INIT")),
                ir.Closure(params=[], body=run(main)),
            ],
            ty=ir.UNIT,
        )
        items.append(ir.Function(name, [], ir.UNIT, [ir.ExprS(guarded)]))
    return items


def _is_fixture(stmt: ast.stmt) -> bool:
    return isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef) and is_fixture(stmt)


def _top(
    ctx: Ctx, mapper: TypeMapper, stmt: ast.stmt, stats: Counter[str], start: tuple[int, int, int]
) -> list[ir.Item | Deferred | DeferredImpl | DeferredTrait]:
    if isinstance(stmt, (ast.Import, ast.ImportFrom)):
        return [*lower_import(ctx, stmt)]
    if isinstance(stmt, ast.ClassDef):
        res = lower_class(ctx, mapper, stmt)
        stats["functions_total"] += res.methods
        if res.is_model:
            stats["models_total"] += 1
            ctx.model_names.add(stmt.name)
        ctx.set_status(stmt.name, start)
        out: list[ir.Item | Deferred | DeferredImpl | DeferredTrait] = [*res.items]
        if res.deferred is not None:
            out.append(res.deferred)
        return out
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
        if stmt.name != SCRIPT_FN:  # the entry point is not an importable name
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
    start: tuple[int, int, int],
) -> list[ir.Item | Deferred | DeferredImpl | DeferredTrait]:
    if name == "__all__":
        return []
    if isinstance(value, ast.Call) and dotted(value.func).split(".")[-1] in LOGGER_FACTORIES:
        ctx.loggers.add(
            name
        )  # `logger = logging.getLogger(...)`: logger calls become tracing macros
        return []
    if fastapi_lower.is_router_binding(ctx, name, value):
        return []
    if isinstance(value, ast.Call) and dotted(value.func).split(".")[-1] == "NewType":
        assert isinstance(stmt, ast.Assign)
        newtype = lower_newtype(ctx, mapper, stmt)
        stats["models_total"] += 1
        ctx.model_names.add(name)
        ctx.set_status(name, start)
        return [*newtype]
    if ann is None and looks_like_type(ctx, value):
        return _alias(ctx, mapper, name, value, stmt)
    items: list[ir.Item | Deferred | DeferredImpl | DeferredTrait] = []
    if name in ctx.volatile:
        message = f"module value {name} is assigned more than once"
        items.append(todo_item(ctx, "PY2RS032", stmt, message, "const"))
    elif _effectful(ctx, value):
        items.extend(lower_cell(ctx, mapper, name, ann, value, stmt))
    else:
        items.extend(lower_const(ctx, mapper, name, ann, value, stmt))
    for item in items:
        if isinstance(item, ir.TodoItem):
            ident = "".join(c if c.isalnum() else "_" for c in item.marker.split()[1])
            ctx.value_steps[name] = ("stub", ident, stmt.lineno)
            ctx.status[name] = ctx.status_mod[name] = False
    return items


def lower_cell(
    ctx: Ctx, mapper: TypeMapper, name: str, ann: ast.expr | None, value: ast.expr, stmt: ast.stmt
) -> list[ir.Item]:
    """A module value computed by a call: assigned by `py2rs_run` where Python assigns it, read
    through an accessor that runs the module init first when it has not run yet."""
    rust = const_name(name)
    span = ir.span_of(stmt, ctx.col.file)
    try:
        if ctx.async_entry:
            raise Unsupported(
                "PY2RS032", f"module value {name} in a module that runs asyncio.run", stmt
            )
        lw = CallLowerer(ctx, mapper)
        e = lw.expr(value)  # only for its type: the statement is lowered in py2rs_run
        is_bare_final = (
            ann is not None
            and isinstance(ann, (ast.Name, ast.Attribute))
            and dotted(ann).split(".")[-1] == "Final"
        )
        declared = mapper.map(ann, rust) if ann is not None and not is_bare_final else None
        ty = declared if declared is not None and declared.known else peel(e.ty)
        if not ty.known or ty.name in ("Iter", "Fn", "Future"):
            raise Unsupported("PY2RS032", f"module value {name} has no usable type", stmt)
    except Unsupported as exc:
        return [todo_item(ctx, "PY2RS032", stmt, exc.construct, "const")]
    accessor = f"py2rs_get_{rust.lower()}"
    local = lw.shared and lw.mutable_ty(ty) and ctx.cfg.shared != "arc"  # Rc is not Sync
    ty = lw.store_ty(ty)
    ctx.value_steps[name] = ("cell", (value, ty, local), stmt.lineno)
    args: list[ir.RExpr] = [
        ir.Ref(operand=ir.Path(path=rust)),
        ir.lit("str", name, STR),
        ir.Path(path="py2rs_module_init"),
    ]
    if local:
        ctx.consts[name] = ConstInfo(f"{accessor}()", ty, False, accessor)
        cell_ty = T(f"std::cell::OnceCell<{ty.rust()}>")
        cell = ir.Const(
            rust, cell_ty, ir.Path(path="std::cell::OnceCell::new()"), "thread_static", "pub ",
            span=span,
        )  # fmt: skip
        fetch = ir.Call(func=ir.Path(path="rt::module_value_tl"), args=args, ty=ty)
        return [cell, ir.Function(accessor, [], ty, [ir.Return(fetch, True)])]
    ctx.consts[name] = ConstInfo(f"{accessor}()", ty, True, accessor)
    cell = ir.Const(rust, ty, ir.Path(path="std::sync::OnceLock::new()"), "cell", "pub ", span=span)
    ref_ty = T(f"&'static {ty.rust()}")
    fetch = ir.Call(func=ir.Path(path="rt::module_value"), args=args, ty=ref_ty)
    return [cell, ir.Function(accessor, [], ref_ty, [ir.Return(fetch, True)])]


def _alias(
    ctx: Ctx, mapper: TypeMapper, name: str, value: ast.expr, stmt: ast.stmt
) -> list[ir.Item | Deferred | DeferredImpl | DeferredTrait]:
    ty, meta = mapper.map_meta(value, name)
    ctx.aliases[name] = ty
    items: list[ir.Item | Deferred | DeferredImpl | DeferredTrait] = [*mapper.flush()]
    if meta:
        ctx.alias_meta[name] = meta
        for m in meta:
            if not enforceable_meta(m):
                what = f"{name}: annotation metadata {ast.unparse(m)} is not translated"
                items.append(todo_item(ctx, "PY2RS018", stmt, what, "config"))
    if ty.name != camel(name):  # `Mode = Literal[...]` already generated an enum called Mode
        items.append(ir.TypeAlias(camel(name), ty, span=ir.span_of(stmt, ctx.col.file)))
    return items
