"""FastAPI route frontend: APIRouter/FastAPI decorators, parameters, Depends, and HTTPException.

Extracts `@router.<method>(...)` / `@app.<method>(...)` into `ir.Operation` so `render.py` emits
`#[utoipa::path(...)]` attributes automatically, lowers `raise HTTPException(status_code, detail)`
into `rt::PyError::http(status, detail)`, and produces a grouped route-table hint with one
`routes!()` call per distinct path (avoiding utoipa-axum's multi-path startup panic).
"""

from __future__ import annotations

import ast
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..ir import nodes as ir
from ..ir.rtypes import INT, STR, UNIT, RType, T, peel
from ..ir.types import TypeMapper, dotted

if TYPE_CHECKING:
    from .context import Ctx, FuncSig

HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "options"})

# Recognized FastAPI symbols consumed cleanly when imported from `fastapi` or `fastapi.*`.
FASTAPI_SYMBOLS = frozenset(
    {
        "APIRouter",
        "BackgroundTasks",
        "Body",
        "Cookie",
        "Depends",
        "FastAPI",
        "File",
        "FileResponse",
        "Form",
        "HTMLResponse",
        "HTTPException",
        "Header",
        "JSONResponse",
        "Path",
        "PlainTextResponse",
        "Query",
        "RedirectResponse",
        "Request",
        "Response",
        "Security",
        "StreamingResponse",
        "UploadFile",
        "status",
    }
)

_PARAM_LOCATIONS = {
    "Path": "path",
    "Query": "query",
    "Header": "header",
    "Cookie": "cookie",
    "Body": "body",
    "Form": "body",
    "File": "body",
}
_AUTH_HINT = re.compile(
    r"(?i)(auth|caller|user|admin|token|session|claim|permission|role|oauth|owner|scope)"
)
_STATUS_CONST = re.compile(r"^HTTP_(\d{3})_")
_PATH_PARAM = re.compile(r"\{([A-Za-z_]\w*)(?::[^}]*)?\}")


@dataclass(frozen=True)
class RouterInfo:
    name: str
    prefix: str = ""
    tags: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()


@dataclass(frozen=True)
class RouteInfo:
    method: str
    path: str
    handler_rust: str
    operation_id: str
    dependencies: tuple[str, ...] = ()


def _str_lit(node: ast.expr | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _int_status(node: ast.expr | None) -> int | None:
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, int)
        and not isinstance(node.value, bool)
    ):
        return node.value
    if isinstance(node, ast.Attribute):
        m = _STATUS_CONST.match(node.attr)
        if m:
            return int(m.group(1))
    if isinstance(node, ast.Name):
        m = _STATUS_CONST.match(node.id)
        if m:
            return int(m.group(1))
    return None


def _str_list(node: ast.expr | None) -> tuple[str, ...]:
    if not isinstance(node, (ast.List, ast.Tuple)):
        return ()
    return tuple(s for elt in node.elts if (s := _str_lit(elt)) is not None)


def _depends_target(node: ast.expr | None, fastapi_imports: dict[str, str]) -> str | None:
    """Return dependency callable name if `node` is `Depends(fn)` or `Security(fn)`."""
    if not isinstance(node, ast.Call):
        return None
    callee = dotted(node.func).split(".")[-1]
    canonical = fastapi_imports.get(callee, callee)
    if canonical not in ("Depends", "Security"):
        return None
    if node.args:
        return dotted(node.args[0]) or ast.unparse(node.args[0])
    for kw in node.keywords:
        if kw.arg == "dependency":
            return dotted(kw.value) or ast.unparse(kw.value)
    return "dependency"


def _dependencies_list(node: ast.expr | None, fastapi_imports: dict[str, str]) -> tuple[str, ...]:
    if not isinstance(node, (ast.List, ast.Tuple)):
        return ()
    out: list[str] = []
    for elt in node.elts:
        dep = _depends_target(elt, fastapi_imports)
        if dep is not None:
            out.append(dep)
    return tuple(out)


def _join_path(prefix: str, path: str) -> str:
    p1 = prefix.rstrip("/")
    p2 = path if path.startswith("/") else f"/{path}" if path else ""
    joined = f"{p1}{p2}" or "/"
    return re.sub(r"/{2,}", "/", joined)


def _kw(call: ast.Call, name: str) -> ast.expr | None:
    return next((k.value for k in call.keywords if k.arg == name), None)


def register_fastapi(ctx: Ctx, tree: ast.Module) -> None:
    """Record FastAPI imports and `APIRouter(...)` / `FastAPI(...)` bindings in `ctx`."""
    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom) and stmt.level == 0 and stmt.module:
            root = stmt.module.split(".")[0]
            if root == "fastapi":
                for a in stmt.names:
                    local = a.asname or a.name
                    if a.name in FASTAPI_SYMBOLS:
                        ctx.fastapi_imports[local] = a.name
        elif isinstance(stmt, ast.Import):
            for a in stmt.names:
                if a.name == "fastapi":
                    ctx.fastapi_imports[a.asname or "fastapi"] = "fastapi"

    if not ctx.fastapi_imports and ctx.cfg.profile != "fastapi":
        return

    for stmt in tree.body:
        if (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
            and isinstance(stmt.value, ast.Call)
        ):
            name = stmt.targets[0].id
            info = _parse_router_call(name, stmt.value, ctx.fastapi_imports)
            if info is not None:
                ctx.routers[name] = info


def _parse_router_call(
    name: str, call: ast.Call, fastapi_imports: dict[str, str]
) -> RouterInfo | None:
    callee = dotted(call.func).split(".")[-1]
    canonical = fastapi_imports.get(callee, callee)
    if canonical not in ("APIRouter", "FastAPI"):
        return None
    prefix = _str_lit(_kw(call, "prefix")) or ""
    tags = _str_list(_kw(call, "tags"))
    deps = _dependencies_list(_kw(call, "dependencies"), fastapi_imports)
    return RouterInfo(name=name, prefix=prefix, tags=tags, dependencies=deps)


def is_fastapi_import(module: str, name: str) -> bool:
    """True when `from fastapi...` or `from starlette...` import is handled natively."""
    root = module.split(".")[0]
    if root not in ("fastapi", "starlette"):
        return False
    if not name or name in FASTAPI_SYMBOLS:
        return True
    return bool(_STATUS_CONST.match(name))


def is_router_binding(ctx: Ctx, name: str, value: ast.expr) -> bool:
    """True when `name = APIRouter(...)` or `name = FastAPI(...)` was registered."""
    return name in ctx.routers and isinstance(value, ast.Call)


def _annotated_meta(ann: ast.expr | None) -> list[ast.expr]:
    """Return metadata arguments from `Annotated[T, meta1, meta2]`."""
    if not isinstance(ann, ast.Subscript):
        return []
    head = dotted(ann.value).split(".")[-1]
    if head != "Annotated" or not isinstance(ann.slice, ast.Tuple):
        return []
    return list(ann.slice.elts[1:])


def _param_marker(
    ann: ast.expr | None, default: ast.expr | None, fastapi_imports: dict[str, str]
) -> tuple[str | None, str | None, str | None]:
    """Inspect default/Annotated metadata -> `(location_or_depends, description, depends_target)`."""
    candidates: list[ast.expr] = []
    if default is not None:
        candidates.append(default)
    candidates.extend(_annotated_meta(ann))
    for node in candidates:
        dep = _depends_target(node, fastapi_imports)
        if dep is not None:
            return "depends", None, dep
        if isinstance(node, ast.Call):
            callee = dotted(node.func).split(".")[-1]
            canonical = fastapi_imports.get(callee, callee)
            if canonical in _PARAM_LOCATIONS:
                desc = _str_lit(_kw(node, "description"))
                return _PARAM_LOCATIONS[canonical], desc, None
    return None, None, None


def _unshared_type(ty: RType) -> RType:
    """Strip `rt::Shared<...>` wrappers for OpenAPI schema attributes (`utoipa` knows `Item`, not `Shared<Item>`)."""
    inner = peel(ty)
    return RType(inner.name, tuple(_unshared_type(a) for a in inner.args))


def _is_model_type(ctx: Ctx, ty: RType) -> bool:
    inner = peel(ty.args[0]) if ty.name == "Option" and ty.args else peel(ty)
    return ctx.model_by_rust(inner.name) is not None


def extract_route(
    ctx: Ctx,
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    sig: FuncSig,
    mapper: TypeMapper,
) -> tuple[ir.Operation | None, list[ast.expr], list[ir.RStmt]]:
    """Inspect `node.decorator_list` for a FastAPI route decorator.

    Returns `(operation, unhandled_decorators, extra_body_todos)`.
    """
    if not ctx.routers and ctx.cfg.profile != "fastapi":
        return None, list(node.decorator_list), []

    route_dec: ast.Call | None = None
    router_info: RouterInfo | None = None
    method: str | None = None
    unhandled: list[ast.expr] = []

    for dec in node.decorator_list:
        if (
            route_dec is None
            and isinstance(dec, ast.Call)
            and isinstance(dec.func, ast.Attribute)
            and isinstance(dec.func.value, ast.Name)
            and dec.func.value.id in ctx.routers
            and dec.func.attr in HTTP_METHODS
        ):
            route_dec = dec
            router_info = ctx.routers[dec.func.value.id]
            method = dec.func.attr.upper()
        else:
            unhandled.append(dec)

    if route_dec is None or router_info is None or method is None:
        return None, list(node.decorator_list), []

    raw_path = (
        _str_lit(route_dec.args[0]) if route_dec.args else _str_lit(_kw(route_dec, "path"))
    ) or ""
    full_path = _join_path(router_info.prefix, raw_path)
    path_vars = set(_PATH_PARAM.findall(full_path))

    status_code = _int_status(_kw(route_dec, "status_code")) or 200
    op_id = _str_lit(_kw(route_dec, "operation_id")) or sig.rust
    tags = _str_list(_kw(route_dec, "tags")) or router_info.tags
    tag = tags[0] if tags else None

    resp_body: RType | None = None
    rm_node = _kw(route_dec, "response_model")
    if rm_node is not None and not (isinstance(rm_node, ast.Constant) and rm_node.value is None):
        resp_body = _unshared_type(mapper.map(rm_node, f"{node.name}_response"))
    elif sig.ret != UNIT:
        resp_body = _unshared_type(sig.ret)

    op_params: list[ir.OperationParam] = []
    request_body: RType | None = None
    deps: list[str] = list(router_info.dependencies)
    deps.extend(_dependencies_list(_kw(route_dec, "dependencies"), ctx.fastapi_imports))
    extra_todos: list[ir.RStmt] = []

    # Map Python AST arg nodes by name so we can read Annotated metadata alongside ParamSig.
    arg_nodes = {a.arg: a for a in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]}
    for p in sig.params:
        ann = arg_nodes[p.name].annotation if p.name in arg_nodes else None
        loc, desc, dep_target = _param_marker(ann, p.default, ctx.fastapi_imports)
        if loc == "depends" and dep_target is not None:
            deps.append(dep_target)
            marker = ctx.col.todo(
                "PY2RS064",
                arg_nodes.get(p.name, node),
                f"FastAPI Depends({dep_target}) for parameter `{p.name}`: wire auth/dependency extractor BEFORE Query/Json extractors (401/403 before 422)",
                kind="dependency",
            )
            if _AUTH_HINT.search(dep_target) or _AUTH_HINT.search(p.name):
                ctx.col.todos[
                    -1
                ].review_reason = f"FastAPI auth dependency Depends({dep_target}): verify 401/403 runs before 422 and owner checks match"
            extra_todos.append(ir.TodoS(marker))
            continue
        if loc == "body" or (loc is None and _is_model_type(ctx, p.ty)):
            request_body = _unshared_type(p.ty)
            continue
        if loc is None:
            loc = "path" if p.name in path_vars else "query"
        required = loc == "path" or (p.default is None and p.ty.name != "Option")
        op_params.append(ir.OperationParam(p.name, _unshared_type(p.ty), loc, required, desc))

    # Router/route-level dependencies (e.g. `APIRouter(dependencies=[Depends(require_admin)])`).
    for dep in list(router_info.dependencies) + list(
        _dependencies_list(_kw(route_dec, "dependencies"), ctx.fastapi_imports)
    ):
        marker = ctx.col.todo(
            "PY2RS064",
            route_dec,
            f"FastAPI router/route dependency Depends({dep}): enforce via Axum middleware layer before body/query extractors",
            kind="dependency",
        )
        if _AUTH_HINT.search(dep):
            ctx.col.todos[
                -1
            ].review_reason = f"FastAPI auth dependency Depends({dep}): enforce via route-group middleware (401/403 before 422)"
        extra_todos.append(ir.TodoS(marker))

    security = ["bearerAuth"] if any(_AUTH_HINT.search(d) for d in deps) else []
    responses = [ir.Response(status=status_code, description="Success", body=resp_body)]
    if security:
        responses.append(ir.Response(status=401, description="Unauthorized"))
        responses.append(ir.Response(status=403, description="Forbidden"))
    if op_params or request_body is not None:
        responses.append(ir.Response(status=422, description="Validation Error"))

    op = ir.Operation(
        method=method,
        path=full_path,
        operation_id=op_id,
        tag=tag,
        params=op_params,
        request_body=request_body,
        responses=responses,
        security=security,
    )

    if method == "GET":
        ctx.col.diag(
            "PY2RS065",
            route_dec,
            f"GET {full_path}: Axum auto-registers HEAD on GET handlers; register each distinct path in its own routes!() call",
            severity="info",
            construct=f"GET {full_path}",
        )

    ctx.routes.append(
        RouteInfo(
            method=method,
            path=full_path,
            handler_rust=sig.rust,
            operation_id=op_id,
            dependencies=tuple(deps),
        )
    )
    return op, unhandled, extra_todos


def http_exception_call(node: ast.Call) -> tuple[int | ast.expr, ast.expr | None] | None:
    """Extract `(status_code, detail)` from `HTTPException(...)`, or None if unrecognised."""
    status_node: ast.expr | None = node.args[0] if node.args else _kw(node, "status_code")
    detail_node: ast.expr | None = node.args[1] if len(node.args) > 1 else _kw(node, "detail")
    if status_node is None:
        return None
    const_code = _int_status(status_node)
    return (const_code if const_code is not None else status_node), detail_node


def route_table_comment(routes: list[RouteInfo]) -> ir.CommentItem:
    """Emit a grouped utoipa-axum route registration table (one `routes!()` per distinct path)."""
    by_path: dict[str, list[RouteInfo]] = defaultdict(list)
    for r in routes:
        by_path[r.path].append(r)
    lines = [
        "// FastAPI route table (utoipa-axum): keep one `.routes(routes!(...))` per distinct path",
        "// (combining different paths in one `routes!()` compiles and panics at router startup).",
        "// pub fn routes() -> utoipa_axum::router::OpenApiRouter<AppState> {",
        "//     utoipa_axum::router::OpenApiRouter::new()",
    ]
    for path, group in by_path.items():
        handlers = ", ".join(r.handler_rust for r in group)
        methods = "/".join(r.method for r in group)
        lines.append(f"//         .routes(utoipa_axum::routes!({handlers})) // {methods} {path}")
    lines.append("// }")
    return ir.CommentItem(lines)


def status_expr(code: int | ast.expr, lower_expr) -> ir.RExpr:
    """Lower a FastAPI status code literal or expression into a `u16` Rust expression."""
    if isinstance(code, int):
        return ir.lit("int", code, INT)
    val = lower_expr(code)
    return ir.Cast(operand=val, ty=T("u16"))


def detail_expr(node: ast.expr | None, lower_expr, show_fn) -> ir.RExpr:
    if node is None:
        return ir.lit("str", "", STR)
    val = lower_expr(node)
    return show_fn(val, node)
