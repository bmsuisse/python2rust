"""The operations behind every command. Pure functions that return JSON-able dicts.

The CLI and the MCP server both call these, so they always return the same documents.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
from collections import Counter
from pathlib import Path
from typing import Any

from python2rust import __version__
from python2rust._core import get_core
from python2rust.errors import (
    EXIT_FINDINGS,
    EXIT_INTERNAL,
    EXIT_OK,
    SCHEMA_VERSION,
    InternalError,
    UsageError,
)
from python2rust.inputs import Source

STAT_KEYS = ("functions_total", "functions_clean", "models_total", "models_clean", "todo_count")


def envelope(command: str, **fields: Any) -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "command": command, "version": __version__, **fields}


def error_doc(kind: str, message: str, **extra: Any) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "ok": False,
        "error": {"kind": kind, "message": message, **extra},
    }


def load_config(path: str | None) -> Any:
    if path is None:
        return None
    try:
        return get_core().load_config(path)
    except FileNotFoundError:
        raise UsageError(f"config file does not exist: {path}") from None
    except Exception as exc:
        raise UsageError(f"invalid config {path}: {exc}") from exc


def rust_path_for(rel: str) -> str:
    p = Path(rel)
    return (p.parent / ("mod.rs" if p.stem == "__init__" else p.stem + ".rs")).as_posix()


# --- translate ----------------------------------------------------------------------------------


def _handoff(todo: dict[str, Any], rust_file: str | None, hint: str | None) -> dict[str, Any]:
    """Extend a core Todo into the agent-handoff contract (adds `rust_file`, `hint`, `instruction`)."""
    where = (
        f"{rust_file}:{todo['rust_line']}"
        if rust_file
        else f"line {todo['rust_line']} of the generated Rust"
    )
    steps = [
        f"Replace the todo!() for {todo['id']} ({todo['kind']}, {todo['code']}) at {where} with Rust that "
        f"does what the Python at {todo['file']}:{todo['line']} does.",
        "Edit only that span (plus `use` lines); keep every signature, name and the rest of the file unchanged. "
        "Take types and helper names from rust_context; do not invent crate APIs.",
        "Then run `python2rust check` on the Rust file and make sure no new compile error appears.",
    ]
    if hint:
        steps.insert(1, f"Hint from the translator: {hint.rstrip('.')}.")
    if todo["needs_review"]:
        steps.append(
            "This TODO is flagged needs_review"
            + (f" ({todo['review_reason']})" if todo["review_reason"] else "")
            + ": do not treat it as finished; a human or a stronger model must review the result."
        )
    return {**todo, "rust_file": rust_file, "hint": hint, "instruction": " ".join(steps)}


def _call_core(source: str, display: str, config: Any, fmt: bool) -> tuple[Any, list[str]]:
    core = get_core()
    kwargs: dict[str, Any] = {}
    notes: list[str] = []
    if not fmt:
        params = inspect.signature(core.translate_source).parameters
        for name in ("fmt", "format"):
            if name in params:
                kwargs[name] = False
                break
        else:
            notes.append("--no-fmt ignored: this core does not expose a formatting switch")
    return core.translate_source(source, display, config, **kwargs), notes


def translate_one(src: Source, config: Any, *, fmt: bool = True) -> dict[str, Any]:
    """Translate one source into a per-file result (status: clean | todo | error | internal_error)."""
    entry: dict[str, Any] = {
        "file": src.display,
        "status": "error",
        "rust_path": None,
        "rust": None,
    }
    entry.update(stats=dict.fromkeys(STAT_KEYS, 0), diagnostics=[], todos=[], notes=[], error=None)
    if src.text is None:
        entry["error"] = src.read_error
        return entry
    try:
        result, entry["notes"] = _call_core(src.text, src.display, config, fmt)
    except SyntaxError as exc:
        entry["error"] = f"syntax error: {exc}"
        return entry
    except Exception as exc:  # a core crash on one file must not lose the others
        entry["status"] = "internal_error"
        entry["error"] = f"{type(exc).__name__}: {exc}"
        return entry
    diags = sorted(
        (dataclasses.asdict(d) for d in result.diagnostics),
        key=lambda d: (d["line"], d["col"], d["code"], d["message"]),
    )
    hints = {(d["line"], d["code"]): d["hint"] for d in diags if d.get("hint")}
    todos = sorted(
        (dataclasses.asdict(t) for t in result.todos),
        key=lambda t: (t["line"], t["rust_line"], t["id"]),
    )
    entry["rust"] = result.rust
    entry["diagnostics"] = diags
    entry["todos"] = [_handoff(t, None, hints.get((t["line"], t["code"]))) for t in todos]
    entry["stats"] = {**dict.fromkeys(STAT_KEYS, 0), **result.stats}
    has_error = any(d["severity"] == "error" for d in diags)
    entry["status"] = "error" if has_error else ("todo" if todos else "clean")
    return entry


def write_outputs(entry: dict[str, Any], rel: str, out_dir: Path) -> None:
    """Write `<name>.rs`, `<name>.todo.json` and `<name>.diagnostics.json`; drop the inline source."""
    if not entry["rust"]:
        entry["rust"] = None
        return
    rs = out_dir / rust_path_for(rel)
    rs.parent.mkdir(parents=True, exist_ok=True)
    rs.write_text(entry["rust"], encoding="utf-8")
    entry["rust_path"] = rs.as_posix()
    entry["rust"] = None
    entry["todos"] = [_rehandoff(t, entry["rust_path"]) for t in entry["todos"]]
    for suffix, data in (
        (".todo.json", entry["todos"]),
        (".diagnostics.json", entry["diagnostics"]),
    ):
        text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
        rs.with_name(rs.stem + suffix).write_text(text, encoding="utf-8")


def _rehandoff(todo: dict[str, Any], rust_file: str) -> dict[str, Any]:
    base = {k: v for k, v in todo.items() if k not in ("rust_file", "hint", "instruction")}
    return _handoff(base, rust_file, todo.get("hint"))


def summarize(entries: list[dict[str, Any]]) -> dict[str, Any]:
    stats = Counter()
    for e in entries:
        stats.update(e["stats"])
    sev = Counter(d["severity"] for e in entries for d in e["diagnostics"])
    status = Counter(e["status"] for e in entries)
    return {
        "files": len(entries),
        "files_clean": status["clean"],
        "files_with_todos": status["todo"],
        "files_failed": status["error"] + status["internal_error"],
        **{k: stats[k] for k in STAT_KEYS},
        "needs_review_count": sum(t["needs_review"] for e in entries for t in e["todos"]),
        "error_count": sev["error"],
        "warning_count": sev["warning"],
    }


def exit_code(entries: list[dict[str, Any]]) -> int:
    if any(e["status"] == "internal_error" for e in entries):
        return EXIT_INTERNAL
    return EXIT_OK if all(e["status"] == "clean" for e in entries) else EXIT_FINDINGS


def translate_doc(
    entries: list[dict[str, Any]], command: str = "translate"
) -> tuple[dict[str, Any], int]:
    code = exit_code(entries)
    return envelope(command, ok=code == EXIT_OK, summary=summarize(entries), files=entries), code


# --- check --------------------------------------------------------------------------------------


def check_doc(entries: list[dict[str, Any]], cargo: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Combine the translation results (may be empty for raw .rs input) with the cargo result."""
    translation, code = None, EXIT_OK
    if entries:
        tdoc, code = translate_doc(entries)
        translation = {"summary": tdoc["summary"], "files": tdoc["files"]}
    if cargo["status"] != "ok":
        code = max(code, EXIT_FINDINGS)
    return envelope("check", ok=code == EXIT_OK, translation=translation, cargo=cargo), code


# --- todos --------------------------------------------------------------------------------------


def todos_doc(
    entries: list[dict[str, Any]], *, only_review: bool = False
) -> tuple[dict[str, Any], int]:
    todos = [t for e in entries for t in e["todos"] if t["needs_review"] or not only_review]
    problems = [
        {"file": e["file"], "status": e["status"], "error": e["error"]}
        for e in entries
        if e["status"] in ("error", "internal_error")
    ]
    code = exit_code(entries)
    return envelope(
        "todos", ok=code == EXIT_OK, count=len(todos), todos=todos, failed_files=problems
    ), code


# --- coverage -----------------------------------------------------------------------------------


def _pct(part: int, whole: int) -> float:
    return round(100.0 * part / whole, 1) if whole else 100.0


def coverage_doc(entries: list[dict[str, Any]]) -> tuple[dict[str, Any], int]:
    totals = summarize(entries)
    totals["functions_clean_pct"] = _pct(totals["functions_clean"], totals["functions_total"])
    totals["models_clean_pct"] = _pct(totals["models_clean"], totals["models_total"])
    by_kind = Counter(t["kind"] for e in entries for t in e["todos"])
    by_todo_code = Counter(t["code"] for e in entries for t in e["todos"])
    by_diag_code = Counter(d["code"] for e in entries for d in e["diagnostics"])
    files = [
        {
            "file": e["file"],
            "status": e["status"],
            **e["stats"],
            "diagnostics": len(e["diagnostics"]),
        }
        for e in entries
    ]
    doc = envelope(
        "coverage",
        totals=totals,
        todos_by_construct=dict(sorted(by_kind.items(), key=lambda kv: (-kv[1], kv[0]))),
        todos_by_code=dict(sorted(by_todo_code.items())),
        diagnostics_by_code=dict(sorted(by_diag_code.items())),
        files=files,
    )
    doc["markdown"] = coverage_markdown(doc)
    code = exit_code(entries)
    doc["ok"] = code == EXIT_OK
    return doc, code


def coverage_markdown(doc: dict[str, Any]) -> str:
    t = doc["totals"]
    lines = [
        "| metric | value |",
        "|---|---:|",
        f"| files | {t['files']} |",
        f"| files clean (no TODO, no error) | {t['files_clean']} |",
        f"| files with TODOs | {t['files_with_todos']} |",
        f"| files failed | {t['files_failed']} |",
        f"| functions clean / total | {t['functions_clean']} / {t['functions_total']} ({t['functions_clean_pct']}%) |",
        f"| models clean / total | {t['models_clean']} / {t['models_total']} ({t['models_clean_pct']}%) |",
        f"| TODOs | {t['todo_count']} |",
        f"| TODOs needing review | {t['needs_review_count']} |",
    ]
    if doc["todos_by_construct"]:
        lines += ["", "| construct | TODOs |", "|---|---:|"]
        lines += [f"| {k} | {v} |" for k, v in doc["todos_by_construct"].items()]
    return "\n".join(lines) + "\n"


def run_translate(
    sources: list[Source], config_path: str | None, *, fmt: bool = True
) -> list[dict[str, Any]]:
    """Translate every source with one shared config; raises UsageError for a bad config."""
    config = load_config(config_path)
    try:
        return [translate_one(s, config, fmt=fmt) for s in sources]
    except ImportError as exc:  # the core itself is broken
        raise InternalError(f"cannot load the translator core: {exc}") from exc
