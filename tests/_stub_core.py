"""A minimal stand-in core for the few tests that prove the CLI is core-agnostic.

It implements the public core contract (`translate_source`, `load_config`, `DIAGNOSTIC_CODES`,
`Diagnostic`, `Todo`, `TranslateResult`) for a tiny typed subset. It is test-only: it lives outside
the package and is never shipped; tests install it with `python2rust._core.set_core`. Everything
else runs against the real core.
"""

from __future__ import annotations

import ast
import hashlib
from dataclasses import dataclass, field

DIAGNOSTIC_CODES: dict[str, str] = {
    "PY2RS001": "unsupported construct: no translation rule exists, a todo!() was emitted",
    "PY2RS002": "the Python source could not be parsed",
    "PY2RS003": "missing or unmappable type annotation, the Rust type is a placeholder",
    "PY2RS004": "import has no entry in the library map, the Rust path is unknown",
    "PY2RS005": "dynamic Python feature (eval, exec, getattr, ...) with no static Rust form",
    "PY2RS006": "translated, but the code touches a sensitive area and needs human review",
    "PY2RS007": "rustfmt failed, the unformatted Rust was written instead",
}

CONSTRUCTS: list[dict[str, object]] = [
    {"id": "stmt.Return", "name": "Return statement", "status": "partial", "phase": "0.1", "codes": []},
]  # fmt: skip

_DYNAMIC = {"eval", "exec", "getattr", "setattr", "hasattr", "globals", "locals", "__import__"}
_SENSITIVE = ("hashlib", "hmac", "secrets", "subprocess")
_TYPES = {"int": "i64", "float": "f64", "str": "String", "bool": "bool", "None": "()"}
_KEYWORDS = {"as", "async", "await", "dyn", "fn", "impl", "let", "loop", "match", "mod", "move", "mut",
    "ref", "self", "static", "struct", "trait", "type", "use", "where", "box", "do", "final", "try", "yield"}  # fmt: skip
_OPS: dict[type, str] = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*"}


@dataclass(frozen=True)
class Diagnostic:
    code: str
    severity: str  # "error" | "warning" | "info"
    message: str
    file: str
    line: int
    col: int
    construct: str | None = None
    hint: str | None = None


@dataclass(frozen=True)
class Todo:
    id: str
    code: str
    file: str
    line: int
    python_snippet: str
    rust_context: str
    rust_line: int
    kind: str
    needs_review: bool
    review_reason: str | None


@dataclass(frozen=True)
class TranslateResult:
    rust: str
    diagnostics: tuple[Diagnostic, ...]
    todos: tuple[Todo, ...]
    stats: dict[str, int] = field(default_factory=dict)
    # [{"rust_line", "py_file", "py_line", "py_end_line", "item"}], sorted by rust_line
    source_map: tuple[dict[str, object], ...] = ()


@dataclass(frozen=True)
class Config:
    path: str | None = None
    format: bool = True
    vendor_runtime: bool = False


def load_config(path: str | None) -> Config:
    if path is not None:
        import tomllib

        with open(path, "rb") as fh:
            tomllib.load(fh)  # raises on invalid TOML
    return Config(path)


def _ident(name: str) -> str:
    return f"r#{name}" if name in _KEYWORDS else name


def _rust_type(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Name) and node.id in _TYPES:
        return _TYPES[node.id]
    if isinstance(node, ast.Constant) and node.value is None:
        return "()"
    is_list = isinstance(node, ast.Subscript) and ast.unparse(node.value) == "list"
    if isinstance(node, ast.Subscript) and is_list and (inner := _rust_type(node.slice)):
        return f"Vec<{inner}>"
    return None


def _simple_expr(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return _ident(node.id)
    if isinstance(node, ast.Constant) and isinstance(node.value, int | float):
        return repr(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        left, right = _simple_expr(node.left), _simple_expr(node.right)
        return f"({left} {_OPS[type(node.op)]} {right})" if left and right else None
    return None


def _todo_id(code: str, kind: str, node: ast.AST) -> str:
    """Stable id: a hash of the construct and the normalised snippet, not a counter."""
    return hashlib.sha256(f"{code}|{kind}|{ast.unparse(node)}".encode()).hexdigest()[:10]


def translate_source(
    source: str, path: str = "<string>", config: Config | None = None
) -> TranslateResult:
    diags: list[Diagnostic] = []
    todos: list[Todo] = []
    out: list[str] = []
    smap: list[dict[str, object]] = []
    stats = dict.fromkeys(
        ("functions_total", "functions_clean", "models_total", "models_clean", "todo_count"), 0
    )
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError as exc:
        diags.append(
            Diagnostic("PY2RS002", "error", str(exc.msg), path, exc.lineno or 1, exc.offset or 0)
        )
        return TranslateResult("", tuple(diags), (), stats)

    def emit(line: str, node: ast.AST | None = None, item: str = "") -> None:
        out.append(line)
        if node is not None:
            start = getattr(node, "lineno", 1)
            smap.append(
                {
                    "rust_line": len(out),
                    "py_file": path,
                    "py_line": start,
                    "py_end_line": getattr(node, "end_lineno", start),
                    "item": item,
                }
            )

    def add_todo(node: ast.AST, code: str, kind: str, rust_head: str) -> str:
        snippet = ast.unparse(node)
        sensitive = next((w for w in _SENSITIVE if w in snippet), None)
        line = getattr(node, "lineno", 1)
        tid = _todo_id(code, kind, node)
        todos.append(
            Todo(
                id=tid,
                code=code,
                file=path,
                line=line,
                python_snippet=snippet,
                rust_context=rust_head,
                rust_line=len(out) + 1,
                kind=kind,
                needs_review=sensitive is not None,
                review_reason=f"uses {sensitive}" if sensitive else None,
            )
        )
        diags.append(
            Diagnostic(
                code,
                "warning",
                f"{kind}: translated to todo!()",
                path,
                line,
                getattr(node, "col_offset", 0),
                kind,
                "translate by hand from the python snippet",
            )
        )
        return tid

    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            stats["functions_total"] += 1
            params = [
                f"{_ident(a.arg)}: {_rust_type(a.annotation) or '()'}" for a in node.args.args
            ]
            prefix = "async " if isinstance(node, ast.AsyncFunctionDef) else ""
            head = f"pub {prefix}fn {_ident(node.name)}({', '.join(params)}) -> {_rust_type(node.returns) or '()'} {{"
            body = [
                n
                for n in node.body
                if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))
            ]
            first = body[0] if len(body) == 1 else None
            expr = (
                _simple_expr(first.value) if isinstance(first, ast.Return) and first.value else None
            )
            emit(head, node, node.name)
            if expr is not None:
                emit(f"    {expr}", first, node.name)
                stats["functions_clean"] += 1
            else:
                dynamic = any(
                    isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Name)
                    and n.func.id in _DYNAMIC
                    for n in ast.walk(node)
                )
                tid = add_todo(node, "PY2RS005" if dynamic else "PY2RS001", "function-body", head)
                emit(
                    f'    todo!("python2rust:{tid} {node.name} at {path}:{node.lineno}")',
                    node,
                    node.name,
                )
            emit("}")
        elif isinstance(node, ast.ClassDef):
            stats["models_total"] += 1
            stats["models_clean"] += 1
            emit(f"pub struct {_ident(node.name)} {{", node, node.name)
            for f in (n for n in node.body if isinstance(n, ast.AnnAssign)):
                name = f.target.id if isinstance(f.target, ast.Name) else "_"
                emit(f"    pub {name}: {_rust_type(f.annotation) or '()'},", f, node.name)
            emit("}")
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            ty = _rust_type(node.annotation)
            val = _simple_expr(node.value) if node.value else None
            if ty and val:
                emit(f"pub const {node.target.id}: {ty} = {val};", node, node.target.id)
        emit("")
    stats["todo_count"] = len(todos)
    return TranslateResult("\n".join(out), tuple(diags), tuple(todos), stats, tuple(smap))
