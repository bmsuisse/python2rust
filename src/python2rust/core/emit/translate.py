"""translate_source: parse, lower to IR, run passes, emit, format, and assemble the result."""

from __future__ import annotations

import ast
import subprocess
import sys
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from importlib import resources
from typing import TypedDict

from ..config import Config
from ..diagnostics import DIAGNOSTIC_CODES, DRIFT_CODES, Collector, Diagnostic, Todo
from ..frontend.module import _rust_name, build_module
from ..frontend.symbols import ProjectContext, export_symbols
from ..ir.types import TypeMapper
from ..lower.context import Ctx
from ..lower.testing import TestEntry
from .crates import CrateSpec, required_crates
from .render import SourceMapEntry, extract_markers, render_module


class DriftEntry(TypedDict):
    """One drift-ledger row (info diagnostics with a PY2RS041..PY2RS049 drift code)."""

    code: str
    file: str
    line: int
    message: str
    construct: str | None


@dataclass(frozen=True)
class TranslateResult:
    rust: str
    diagnostics: tuple[Diagnostic, ...]
    todos: tuple[Todo, ...]
    stats: dict[str, int]
    source_map: list[SourceMapEntry] = field(default_factory=list)
    schemas: tuple[str, ...] = ()  # Rust names deriving ToSchema, for `render_api_docs`
    tests: tuple[TestEntry, ...] = ()  # translated/dropped tests with their stable ids
    drift: tuple[DriftEntry, ...] = ()  # the drift ledger: where Rust may differ from Python
    required_features: tuple[str, ...] = ()  # python2rust-rt features the output calls into
    required_crates: dict[str, CrateSpec] = field(
        default_factory=dict
    )  # crate -> version + features
    not_clean: tuple[str, ...] = ()  # Rust names of the items counted not clean


def runtime_source() -> str:
    """The python2rust-rt crate source (for `vendor_runtime` and for writing a standalone file)."""
    return resources.files("python2rust.core").joinpath("rt_lib.rs").read_text(encoding="utf-8")


MAX_FORMAT_CLOSURE_DEPTH = 12


def _closure_depth(tree: ast.AST, depth: int = 0) -> int:
    """The deepest nesting of lambdas below `tree`."""
    deepest = depth
    for child in ast.iter_child_nodes(tree):
        here = depth + isinstance(child, ast.Lambda)
        deepest = max(deepest, _closure_depth(child, here))
    return deepest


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


def _locate(todo_id: str, lines: list[str]) -> int:
    """Index of the line holding the TODO's `todo!(` token (its comment for types); -1 if absent."""
    needle = f"python2rust {todo_id} "
    for i, line in enumerate(lines):
        if needle in line:
            for j in range(i, max(i - 4, -1), -1):  # rustfmt may wrap `todo!(` onto its own line
                if "todo!(" in lines[j]:
                    return j
            return i
    return -1


def _context(lines: list[str], i: int) -> str:
    """The item that holds line `i` (rustfmt separates items by blank lines) plus 3 lines each side."""
    start, end = i, i
    while start > 0 and lines[start - 1].strip():
        start -= 1
    while end + 1 < len(lines) and lines[end + 1].strip():
        end += 1
    return "\n".join(lines[max(0, start - 3) : end + 4])


def _finish_todos(col: Collector, text: str) -> tuple[Todo, ...]:
    lines = text.splitlines()
    out: list[Todo] = []
    for p in col.todos:
        i = _locate(p.id, lines)
        context = _context(lines, i) if i >= 0 else ""
        out.append(
            Todo(
                p.id,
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
        "models_clean_modulo_int_range": 0,
        "module_init_effects": 0,
        "functions_clean_if_init_run": 0,
        "models_clean_if_init_run": 0,
        "todo_count": 0,
    }
    return TranslateResult(f"// python2rust {text} ({path})\n", (diag,), (), stats)


def translate_source(
    source: str,
    path: str = "<string>",
    config: Config | None = None,
    *,
    project: ProjectContext | None = None,
) -> TranslateResult:
    """Translate Python `source` to Rust. Never raises, never runs the source (`ast.parse` only).

    `project` is set by `translate_project`: imports of other project modules then resolve, and
    this module's exports are recorded in the project's symbol table.
    """
    cfg = config or Config()
    source = source.removeprefix("\ufeff")  # CPython accepts a UTF-8 byte order mark
    if len(source.encode("utf-8", errors="replace")) > cfg.max_source_bytes:
        return _failure(
            path, "PY2RS050", f"input is larger than the {cfg.max_source_bytes} byte limit"
        )
    with _deep_recursion():
        try:
            return _translate(source, path, cfg, project)
        except Exception as exc:
            return _failure(path, "PY2RS002", f"internal error: {type(exc).__name__}: {exc}"[:200])


def _translate(
    source: str, path: str, cfg: Config, project: ProjectContext | None
) -> TranslateResult:
    try:
        tree = ast.parse(source, filename=path)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        return _syntax_error(exc, path)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and any("\ud800" <= ch <= "\udfff" for ch in node.value)
        ):
            return _failure(
                path, "PY2RS062", DIAGNOSTIC_CODES["PY2RS062"], node.lineno, node.col_offset
            )
    col = Collector(path, source)
    ctx = Ctx(cfg, col)
    if cfg.int_overflow not in ("checked", "wrapping", "native"):
        col.diag(
            "PY2RS041",
            None,
            f"int_overflow={cfg.int_overflow!r} is not implemented (no bigint yet): behaves as 'checked'",
            severity="info",
            construct="int_overflow",
        )
    ctx.load_comments()
    ctx.project = project
    if cfg.shared == "arc":
        ctx.features.add("arc")  # the runtime's Shared<T> is an Arc<RwLock<T>>
    build = build_module(tree, ctx, TypeMapper(ctx))
    if project is not None:
        project.index.modules[project.module] = export_symbols(ctx, build.module, project)
    runtime = runtime_source() if cfg.vendor_runtime else None
    text = render_module(build.module, path, runtime, cfg.set_type)
    unformatted = False
    if cfg.format:
        depth = _closure_depth(tree)
        if depth > MAX_FORMAT_CLOSURE_DEPTH:  # rustfmt needs minutes for deeply nested closures
            error = f"skipped: {depth} nested lambdas make rustfmt too slow"
        else:
            text, error = format_rust(text)
        if error:
            unformatted = True
            col.diag("PY2RS031", None, f"rustfmt: {error}")
    text, source_map = extract_markers(text, path)
    todos = _finish_todos(col, text)
    stats = {
        k: build.stats.get(k, 0)
        for k in (
            "functions_total",
            "functions_clean",
            "models_total",
            "models_clean",
            "models_clean_modulo_int_range",
            "module_init_effects",
            "functions_clean_if_init_run",
            "models_clean_if_init_run",
        )
    }
    if unformatted:  # the marker lines may not be where `todos` says: never count it clean
        for key in ("functions_clean", "models_clean", "models_clean_modulo_int_range"):
            stats[key] = 0
        build.not_clean = tuple(sorted({_rust_name(ctx, n) for n in ctx.status}))
    stats["todo_count"] = len(todos)
    for t in todos:
        stats[f"todo.{t.code}"] = stats.get(f"todo.{t.code}", 0) + 1
    for d in col.diagnostics:
        if d.severity == "info" and d.code in DRIFT_CODES:
            stats[f"drift.{d.code}"] = stats.get(f"drift.{d.code}", 0) + 1
    for (
        root,
        count,
    ) in ctx.imports_unmapped.items():  # the histogram that drives the import/library map
        stats[f"import.{root}"] = count
    for missing, n in ctx.unresolved.items():  # project imports that did not resolve
        stats[f"unresolved.{missing}"] = n
    stats["escape_hatch.template"] = ctx.templates  # user-supplied Rust text in the IR
    for status in ("translated", "partial", "dropped"):
        count = sum(1 for t in ctx.tests if t["status"] == status)
        if count:
            stats[f"test.{status}"] = count
    stats["needs_review"] = sum(1 for d in col.diagnostics if d.code == "PY2RS030")
    drift = tuple(
        DriftEntry(code=d.code, file=d.file, line=d.line, message=d.message, construct=d.construct)
        for d in col.diagnostics
        if d.severity == "info" and d.code in DRIFT_CODES
    )
    return TranslateResult(
        text,
        tuple(col.diagnostics),
        todos,
        stats,
        source_map,
        tuple(dict.fromkeys(ctx.schemas)),
        tuple(ctx.tests),
        drift,
        tuple(sorted(ctx.features)),
        required_crates(text, ctx.features),
        build.not_clean,
    )
