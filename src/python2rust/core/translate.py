"""translate_source: parse, lower to IR, run passes, emit, format, and assemble the result."""

from __future__ import annotations

import ast
import subprocess
from dataclasses import dataclass, field
from importlib import resources

from .config import Config
from .context import Ctx
from .diagnostics import Collector, Diagnostic, Todo, rust_escape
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


def runtime_source() -> str:
    """The python2rust-rt crate source (for `vendor_runtime` and for writing a standalone file)."""
    return resources.files("python2rust.core").joinpath("rt_lib.rs").read_text(encoding="utf-8")


def format_rust(text: str, timeout: float = 30.0) -> tuple[str, str | None]:
    """Run `rustfmt --edition 2024`; returns (text, error). On any failure the input is returned."""
    try:
        done = subprocess.run(
            ["rustfmt", "--edition", "2024"], input=text, capture_output=True, text=True, timeout=timeout, check=False
        )
    except FileNotFoundError:
        return text, "rustfmt is not installed"
    except subprocess.TimeoutExpired:
        return text, "rustfmt timed out"
    if done.returncode != 0:
        return text, (done.stderr.strip().splitlines() or ["rustfmt failed"])[0]
    return done.stdout, None


def _syntax_error(source: str, path: str, exc: Exception) -> TranslateResult:
    line = getattr(exc, "lineno", 0) or 0
    col = (getattr(exc, "offset", 0) or 0) - 1
    msg = getattr(exc, "msg", None) or str(exc) or type(exc).__name__
    diag = Diagnostic("PY2RS001", "error", f"syntax error: {msg}", path, line, max(col, 0), None, None)
    rust = f"// python2rust PY2RS001: syntax error at {path}:{line}: {msg}\n".replace("\n//", " ")
    stats = {"functions_total": 0, "functions_clean": 0, "models_total": 0, "models_clean": 0, "todo_count": 0}
    return TranslateResult(rust, (diag,), (), stats)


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
            Todo(tid, p.code, col.file, p.line, p.snippet, context, i + 1 if i >= 0 else 0, p.kind, bool(p.review_reason), p.review_reason)
        )
    return tuple(out)


def translate_source(source: str, path: str = "<string>", config: Config | None = None) -> TranslateResult:
    """Translate Python `source` to Rust. Never raises: problems become diagnostics and todo!()s."""
    cfg = config or Config()
    try:
        tree = ast.parse(source, filename=path)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        return _syntax_error(source, path, exc)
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
    stats = {k: build.stats.get(k, 0) for k in ("functions_total", "functions_clean", "models_total", "models_clean")}
    stats["todo_count"] = len(todos)
    for t in todos:
        stats[f"todo.{t.code}"] = stats.get(f"todo.{t.code}", 0) + 1
    for d in col.diagnostics:
        if d.severity == "info" and d.code in {"PY2RS041", "PY2RS042", "PY2RS043", "PY2RS044", "PY2RS045", "PY2RS046", "PY2RS047"}:
            stats[f"drift.{d.code}"] = stats.get(f"drift.{d.code}", 0) + 1
    stats["needs_review"] = sum(1 for d in col.diagnostics if d.code == "PY2RS030")
    return TranslateResult(text, tuple(col.diagnostics), todos, stats, source_map)
