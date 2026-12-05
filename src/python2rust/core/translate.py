"""translate_source: parse, lower to IR, run passes, emit, format, and assemble the result."""

from __future__ import annotations

import ast
import subprocess
import sys
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from importlib import resources

from .config import Config
from .context import Ctx
from .diagnostics import DRIFT_CODES, Collector, Diagnostic, Todo, rust_escape
from .emit import extract_markers, render_module
from .module import build_module
from .types import TypeMapper


@dataclass(frozen=True)
class TranslateResult:
    rust: str
    diagnostics: tuple[Diagnostic, ...]
    todos: tuple[Todo, ...]
    stats: dict[str, int]
    source_map: list[dict[str, object]] = field(default_factory=list)
    schemas: tuple[str, ...] = ()  # Rust names deriving ToSchema, for `render_api_docs`


def runtime_source() -> str:
    """The python2rust-rt crate source (for `vendor_runtime` and for writing a standalone file)."""
    return resources.files("python2rust.core").joinpath("rt_lib.rs").read_text(encoding="utf-8")


def format_rust(text: str, timeout: float = 30.0) -> tuple[str, str | None]:
    """Run `rustfmt --edition 2024`; returns (text, error). On any failure the input is returned."""
    try:
        done = subprocess.run(
            ["rustfmt", "--edition", "2024"],
            input=text,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return text, "rustfmt is not installed"
    except subprocess.TimeoutExpired:
        return text, "rustfmt timed out"
    if done.returncode != 0:
        return text, (done.stderr.strip().splitlines() or ["rustfmt failed"])[0]
    return done.stdout, None


def _syntax_error(exc: Exception, path: str) -> TranslateResult:
    if isinstance(
        exc, (RecursionError, MemoryError)
    ):  # not a syntax problem: the input is too big or too nested
        hint = "split the file or flatten the deeply nested expression"
        return _failure(
            path, "PY2RS050", f"input too complex to parse ({type(exc).__name__})", hint=hint
        )
    line = getattr(exc, "lineno", 0) or 0
    msg = getattr(exc, "msg", None) or str(exc) or type(exc).__name__
    return _failure(
        path, "PY2RS001", f"syntax error: {msg}", line, (getattr(exc, "offset", 0) or 0) - 1
    )


def _locate(pending_marker: str, lines: list[str], start: int) -> int:
    """Index of the first line at/after `start` containing the TODO marker (-1 if absent)."""
    needles = (rust_escape(pending_marker), pending_marker)
    for i in range(start, len(lines)):
        if any(n in lines[i] for n in needles):
            return i
    return -1


def _finish_todos(col: Collector, text: str) -> tuple[Todo, ...]:
    lines = text.splitlines()
    out: list[Todo] = []
    seen: dict[str, int] = {}
    cursor = 0
    for p in col.todos:
        i = _locate(p.marker, lines, cursor)
        if i < 0:
            i = _locate(p.marker, lines, 0)
        else:
            cursor = i
        tid = p.stable_id()
        seen[tid] = seen.get(tid, 0) + 1
        if seen[tid] > 1:
            tid = f"{tid}-{seen[tid]}"
        context = "\n".join(lines[max(0, i - 5) : i + 6]) if i >= 0 else ""
        out.append(
            Todo(
                tid,
                p.code,
                col.file,
                p.line,
                p.snippet,
                context,
                i + 1 if i >= 0 else 0,
                p.kind,
                bool(p.review_reason),
                p.review_reason,
            )
        )
    return tuple(out)


@contextmanager
def _deep_recursion(limit: int = 10_000) -> Generator[None]:
    """Pure-Python recursion is cheap in 3.12+; give hostile-but-bounded input room before it is a TODO."""
    old = sys.getrecursionlimit()
    sys.setrecursionlimit(max(old, limit))
    try:
        yield
    finally:
        sys.setrecursionlimit(old)


def _failure(
    path: str, code: str, message: str, line: int = 0, col: int = 0, hint: str | None = None
) -> TranslateResult:
    diag = Diagnostic(code, "error", message, path, line, max(col, 0), None, hint)
    text = " ".join(f"{code}: {message}".split())
    stats = {
        "functions_total": 0,
        "functions_clean": 0,
        "models_total": 0,
        "models_clean": 0,
        "todo_count": 0,
    }
    return TranslateResult(f"// python2rust {text} ({path})\n", (diag,), (), stats)


def translate_source(
    source: str, path: str = "<string>", config: Config | None = None
) -> TranslateResult:
    """Translate Python `source` to Rust. Never raises, never runs the source (`ast.parse` only)."""
    cfg = config or Config()
    if len(source.encode("utf-8", errors="replace")) > cfg.max_source_bytes:
        return _failure(
            path, "PY2RS050", f"input is larger than the {cfg.max_source_bytes} byte limit"
        )
    with _deep_recursion():
        try:
            return _translate(source, path, cfg)
        except Exception as exc:
            return _failure(path, "PY2RS002", f"internal error: {type(exc).__name__}: {exc}"[:200])


def _translate(source: str, path: str, cfg: Config) -> TranslateResult:
    try:
        tree = ast.parse(source, filename=path)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        return _syntax_error(exc, path)
    col = Collector(path, source)
    ctx = Ctx(cfg, col)
    ctx.load_comments()
    build = build_module(tree, ctx, TypeMapper(ctx))
    runtime = runtime_source() if cfg.vendor_runtime else None
    text = render_module(build.module, path, runtime)
    if cfg.format:
        text, error = format_rust(text)
        if error:
            col.diag("PY2RS031", None, f"rustfmt: {error}")
    text, source_map = extract_markers(text)
    todos = _finish_todos(col, text)
    stats = {
        k: build.stats.get(k, 0)
        for k in ("functions_total", "functions_clean", "models_total", "models_clean")
    }
    stats["todo_count"] = len(todos)
    for t in todos:
        stats[f"todo.{t.code}"] = stats.get(f"todo.{t.code}", 0) + 1
    for d in col.diagnostics:
        if d.severity == "info" and d.code in DRIFT_CODES:
            stats[f"drift.{d.code}"] = stats.get(f"drift.{d.code}", 0) + 1
    stats["needs_review"] = sum(1 for d in col.diagnostics if d.code == "PY2RS030")
    return TranslateResult(
        text, tuple(col.diagnostics), todos, stats, source_map, tuple(dict.fromkeys(ctx.schemas))
    )
