"""The operations behind every command. Pure functions that return JSON-able dicts.

The CLI and the MCP server both call these, so they always return the same documents.
"""

from __future__ import annotations

import dataclasses
import json
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from python2rust import __version__
from python2rust._core import get_core
from python2rust.agent.patches import PatchStore, apply_overlay, gate_allowlist, unhealed_not_clean
from python2rust.agent.review import apply_floor
from python2rust.cli.inputs import Source
from python2rust.errors import (
    EXIT_COMPILE,
    EXIT_FINDINGS,
    EXIT_INTERNAL,
    EXIT_OK,
    SCHEMA_VERSION,
    InternalError,
    UsageError,
)
from python2rust.verify.check import CheckModule

# The workflow (port, apply, done) translates with every built-in error as a Result, so a fix and the
# Python it replaces can be compared by the kind of error they raise.
WORKFLOW_BUILTIN_ERRORS = "always"

STAT_KEYS = ("functions_total", "functions_clean", "models_total", "models_clean", "todo_count")


def envelope(command: str, **fields: Any) -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "command": command, "version": __version__, **fields}


def error_doc(kind: str, message: str, **extra: Any) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "ok": False,
        "error": {"kind": kind, "message": message, **extra},
    }


def load_config(
    path: str | None,
    *,
    fmt: bool = True,
    vendor_runtime: bool = False,
    builtin_errors: str | None = None,
) -> Any:
    """The core's Config for `path` (None: the core's defaults, represented as None).

    The CLI switches are Config fields: `--no-fmt` sets `format = False`, `--vendor-runtime` sets
    `vendor_runtime = True` and `builtin_errors` (the workflow passes `"always"`, so a built-in error
    is a `Result` a comparison can tell apart by kind) sets `builtin_errors`, with
    `dataclasses.replace` on the loaded config or on `core.Config()`. A core whose Config lacks a
    requested field is an error, never a silently ignored flag.
    """
    core = get_core()
    config = None
    if path is not None:
        try:
            config = core.load_config(path)
        except FileNotFoundError:
            raise UsageError(f"config file does not exist: {path}") from None
        except Exception as exc:
            raise UsageError(f"invalid config {path}: {exc}") from exc
    changes: dict[str, bool | str] = {}
    if not fmt:
        changes["format"] = False
    if vendor_runtime:
        changes["vendor_runtime"] = True
    if builtin_errors is not None:
        changes["builtin_errors"] = builtin_errors
    if not changes:
        return config
    try:
        return dataclasses.replace(config if config is not None else core.Config(), **changes)
    except (AttributeError, TypeError) as exc:
        raise InternalError(
            f"the core's Config cannot honour {', '.join(changes)} (--no-fmt, --vendor-runtime, "
            f"builtin_errors): {exc}"
        ) from exc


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
        f"Fix {todo['id']} ({todo['kind']}, {todo['code']}): write Rust that does what the Python at "
        f"{todo['file']}:{todo['line']} does, to replace the todo!() at {where}.",
        "Do not edit the generated file. Submit only the replacement for that todo!() with "
        f"`python2rust apply {todo['id']} --patch FILE` (or `--patch -` for stdin); it is stored in "
        ".python2rust/patches/ and re-applied on every translate. Keep signatures; take types and "
        "helper names from rust_context; do not invent crate APIs.",
        "`apply` rejects patches containing todo!, unimplemented!, unwrap(, expect(, panic!, #[allow, "
        "Default::default() stand-ins or unsafe, and accepts one only if it passes `cargo check`.",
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


def _new_entry(src: Source) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "file": src.display,
        "status": "error",
        "rust_path": None,
        "rust": None,
    }
    entry.update(
        stats=dict.fromkeys(STAT_KEYS, 0),
        diagnostics=[],
        todos=[],
        patches=[],
        drift=[],
        notes=[],
        required_crates={},
        required_features=[],
        tests=[],
        not_clean=[],
        error=None,
    )
    entry["source_map"] = None
    return entry


def _failed(entry: dict[str, Any], exc: Exception) -> dict[str, Any]:
    """A core crash on one file must not lose the others."""
    if isinstance(exc, SyntaxError):
        entry["error"] = f"syntax error: {exc}"
    else:
        entry["status"] = "internal_error"
        entry["error"] = f"{type(exc).__name__}: {exc}"
    return entry


def _renamed(items: list[dict[str, Any]], key: str, old: str, new: str) -> list[dict[str, Any]]:
    """The core names a file as it was given to it; reports use the display name."""
    return [{**i, key: new} if i.get(key) == old else i for i in items]


def _fill_entry(
    entry: dict[str, Any],
    src: Source,
    result: Any,
    *,
    store: PatchStore | None,
    skip: frozenset[str],
    core_file: str,
    extra_diagnostics: Sequence[Any] = (),
) -> dict[str, Any]:
    diags = sorted(
        _renamed(
            [dataclasses.asdict(d) for d in (*result.diagnostics, *extra_diagnostics)],
            "file",
            core_file,
            src.display,
        ),
        key=lambda d: (d["line"], d["col"], d["code"], d["message"]),
    )
    hints = {(d["line"], d["code"]): d["hint"] for d in diags if d.get("hint")}
    todos = sorted(
        _renamed(
            [apply_floor(dataclasses.asdict(t)) for t in result.todos],
            "file",
            core_file,
            src.display,
        ),
        key=lambda t: (t["line"], t["rust_line"], t["id"]),
    )
    todos = [
        {**_handoff(t, None, hints.get((t["line"], t["code"]))), "state": "open"} for t in todos
    ]
    rust = result.rust
    smap = [dict(e) for e in (getattr(result, "source_map", None) or ())] or None
    if smap:
        smap = _renamed(smap, "py_file", core_file, src.display)
    if store is not None and store.exists() and rust:
        rust, smap, todos, entry["patches"] = apply_overlay(
            rust, smap, todos, store, src.display, skip, src.text
        )
    entry["rust"], entry["source_map"] = rust, smap
    entry["diagnostics"], entry["todos"] = diags, todos
    # the drift ledger: where the Rust may behave differently from the Python (info diagnostics)
    entry["drift"] = sorted(
        _renamed([dict(d) for d in getattr(result, "drift", ())], "file", core_file, src.display),
        key=lambda d: (d["line"], d["code"], d["message"]),
    )
    entry["required_crates"] = dict(getattr(result, "required_crates", {}) or {})
    entry["required_features"] = list(getattr(result, "required_features", ()) or ())
    entry["tests"] = [dict(t) for t in getattr(result, "tests", ()) or ()]
    entry["not_clean"] = list(
        getattr(result, "not_clean", ()) or ()
    )  # items the core counts not clean
    open_todos = sum(t["state"] == "open" for t in todos)
    entry["stats"] = {**dict.fromkeys(STAT_KEYS, 0), **result.stats, "todo_count": open_todos}
    has_error = any(d["severity"] == "error" for d in diags)
    if has_error:
        entry["status"] = "error"
    elif open_todos:
        entry["status"] = "todo"
    elif unhealed_not_clean(entry, src.text or ""):
        entry["status"] = "not_clean"
    else:
        entry["status"] = "clean"
    return entry


def translate_one(
    src: Source,
    config: Any,
    *,
    store: PatchStore | None = None,
    skip: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Translate one source on its own (status: clean | not_clean | todo | error | internal_error).

    With a patch `store` holding accepted patches, they are spliced into the generated Rust.
    The entry also carries `source_map` (list or None); public documents drop it.
    """
    entry = _new_entry(src)
    if src.text is None:
        entry["error"] = src.read_error
        return entry
    try:
        result = get_core().translate_source(src.text, src.display, config)
    except Exception as exc:
        return _failed(entry, exc)
    return _fill_entry(entry, src, result, store=store, skip=skip, core_file=src.display)


def translate_project_group(
    root: str,
    sources: list[Source],
    config: Any,
    *,
    store: PatchStore | None,
    skip: frozenset[str],
) -> list[dict[str, Any]]:
    """Translate the files of one directory together, so imports between them resolve.

    If `root` is itself a package (it has an `__init__.py`), the project root is its parent, so the
    modules are named `pkg.module` the way the code imports them. Each entry also gets `module`: its
    Rust module path, crate-relative file and dependencies. A file the core has no result for is
    translated on its own instead.
    """
    entries = [_new_entry(s) for s in sources]
    top = Path(root).resolve()
    pkg_parts: list[str] = []
    cur = top
    while (cur / "__init__.py").is_file() and cur.name.isidentifier():
        pkg_parts.append(cur.name)
        if cur.parent == cur:
            break
        cur = cur.parent
    if pkg_parts:
        pkg_parts.reverse()
        base, prefix = str(cur), "/".join(pkg_parts) + "/"
    else:
        base, prefix = str(top), ""
    core_rel = {s.display: prefix + s.rel for s in sources}
    try:
        res = get_core().translate_project(base, list(core_rel.values()), config)
    except Exception as exc:
        return [_failed(e, exc) for e in entries]
    info = {m.path: m for m in res.modules}
    cycles: dict[str, list[Any]] = {}
    for d in res.diagnostics:
        cycles.setdefault(d.file, []).append(d)
    out = []
    for src, entry in zip(sources, entries, strict=True):
        key = core_rel[src.display]
        result = res.files.get(key)
        if result is None:  # e.g. a top-level `__init__.py` of a directory that is not a package
            out.append(translate_one(src, config, store=store, skip=skip))
            continue
        _fill_entry(
            entry, src, result, store=store, skip=skip, core_file=key,
            extra_diagnostics=cycles.get(key, ()),
        )  # fmt: skip
        if (m := info.get(key)) is not None:
            entry["module"] = {
                "name": m.name,
                "rust_module": m.rust_module,
                "crate_path": m.rust_path,
                "depends_on": list(m.depends_on),
                "in_cycle": m.in_cycle,
            }
        out.append(entry)
    return out


def translate_sources(
    sources: list[Source],
    config: Any,
    *,
    store: PatchStore | None = None,
    skip: frozenset[str] = frozenset(),
    per_file: bool = False,
) -> list[dict[str, Any]]:
    """Translate `sources`: files found under one directory argument are translated as a project.

    A project (several files under the same directory) resolves imports between its modules, so
    `use crate::a::b::name` replaces an unresolved-import TODO. `per_file` (or a core without project
    mode) translates every file alone.
    """
    entries: list[dict[str, Any] | None] = [None] * len(sources)
    groups: dict[str, list[int]] = {}
    if not per_file and hasattr(get_core(), "translate_project"):
        for i, s in enumerate(sources):
            if s.root is not None and s.text is not None:
                groups.setdefault(s.root, []).append(i)
    for root, idx in groups.items():
        if len(idx) < 2:  # one lone file gains nothing from project mode
            continue
        got = translate_project_group(
            root, [sources[i] for i in idx], config, store=store, skip=skip
        )
        for i, e in zip(idx, got, strict=True):
            entries[i] = e
    return [
        e if e is not None else translate_one(s, config, store=store, skip=skip)
        for s, e in zip(sources, entries, strict=True)
    ]


def write_outputs(entry: dict[str, Any], rel: str, out_dir: Path) -> None:
    """Write `<name>.rs`, `.rs.map`, `.todo.json` and `.diagnostics.json`; drop the inline source."""
    if not entry["rust"]:
        entry["rust"] = None
        return
    rs = out_dir / (entry.get("module") or {}).get("crate_path", rust_path_for(rel))
    rs.parent.mkdir(parents=True, exist_ok=True)
    rs.write_text(entry["rust"], encoding="utf-8")
    entry["rust_path"] = rs.as_posix()
    entry["rust"] = None
    entry["todos"] = [_rehandoff(t, entry["rust_path"]) for t in entry["todos"]]
    sidecars = [(".todo.json", entry["todos"]), (".diagnostics.json", entry["diagnostics"])]
    if entry["source_map"] is not None:
        sidecars.append((".rs.map", entry["source_map"]))
    for suffix, data in sidecars:
        name = rs.name + ".map" if suffix == ".rs.map" else rs.stem + suffix
        (rs.parent / name).write_text(
            json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )


def write_crate_glue(entries: list[dict[str, Any]], out_dir: Path) -> None:
    """In project mode: `lib.rs` and the `pub mod` lines of package `mod.rs` files, so the output
    directory is a crate source tree (`cargo check` it with a Cargo.toml next to src/)."""
    from python2rust.verify.check import module_tree

    placed = [e for e in entries if e.get("rust_path") and e.get("module")]
    if not placed:
        return
    rels = [e["module"]["crate_path"] for e in placed]
    lib, footers = module_tree(rels)
    (out_dir / "lib.rs").write_text(lib, encoding="utf-8")
    for rel, footer in footers.items():
        path = out_dir / rel
        if path.is_file():
            path.write_text(
                path.read_text(encoding="utf-8").rstrip("\n") + "\n" + footer, encoding="utf-8"
            )


def _rehandoff(todo: dict[str, Any], rust_file: str) -> dict[str, Any]:
    base = {k: v for k, v in todo.items() if k not in ("rust_file", "hint", "instruction")}
    return {**_handoff(base, rust_file, todo.get("hint")), "state": todo.get("state", "open")}


def public(entry: dict[str, Any]) -> dict[str, Any]:
    """The entry as it appears in JSON documents (no source map; that is a sidecar)."""
    return {k: v for k, v in entry.items() if k != "source_map"}


def modules_for(sources: list[Source], entries: list[dict[str, Any]]) -> list[CheckModule]:
    """The Rust modules to verify: one per translated file, with its source map and todos."""
    return [
        CheckModule(
            s.display,
            e["rust"],
            e["todos"],
            s.text,
            e["source_map"],
            e.get("required_crates"),
            (e.get("module") or {}).get("crate_path"),
            e.get("tests") or [],
        )
        for s, e in zip(sources, entries, strict=True)
        if e["rust"]
    ]


def summarize(entries: list[dict[str, Any]]) -> dict[str, Any]:
    stats = Counter()
    for e in entries:
        stats.update(e["stats"])
    sev = Counter(d["severity"] for e in entries for d in e["diagnostics"])
    drift = Counter(d["code"] for e in entries for d in e["drift"])
    status = Counter(e["status"] for e in entries)
    return {
        "files": len(entries),
        "files_clean": status["clean"],
        "files_with_todos": status["todo"],
        "files_not_clean": status["not_clean"],
        "files_failed": status["error"] + status["internal_error"],
        # "no TODO" is not "translated and compiling": see functions_check_clean in verify/coverage
        "functions_total": stats["functions_total"],
        "functions_no_todo": stats["functions_clean"],
        "models_total": stats["models_total"],
        "models_no_todo": stats["models_clean"],
        "todo_count": stats["todo_count"],
        "todos_patched": sum(t.get("state") == "patched" for e in entries for t in e["todos"]),
        "needs_review_count": sum(t["needs_review"] for e in entries for t in e["todos"]),
        "error_count": sev["error"],
        "warning_count": sev["warning"],
        # where the Rust may differ from the Python even when it compiles (PY2RS041..PY2RS049)
        "drift_count": sum(drift.values()),
        "not_clean_count": sum(len(e.get("not_clean", ())) for e in entries),
        "drift_by_code": dict(sorted(drift.items())),
    }


def exit_code(entries: list[dict[str, Any]]) -> int:
    if any(e["status"] == "internal_error" for e in entries):
        return EXIT_INTERNAL
    return EXIT_OK if all(e["status"] == "clean" for e in entries) else EXIT_FINDINGS


def translate_doc(
    entries: list[dict[str, Any]], command: str = "translate"
) -> tuple[dict[str, Any], int]:
    code = exit_code(entries)
    files = [public(e) for e in entries]
    return envelope(command, ok=code == EXIT_OK, summary=summarize(entries), files=files), code


# --- check / verify -----------------------------------------------------------------------------


def check_doc(entries: list[dict[str, Any]], cargo: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Combine the translation results (may be empty for raw .rs input) with the cargo result."""
    translation, code = None, EXIT_OK
    if entries:
        tdoc, code = translate_doc(entries)
        translation = {"summary": tdoc["summary"], "files": tdoc["files"]}
    if cargo["status"] == "errors":
        code = EXIT_COMPILE if code != EXIT_INTERNAL else code
    elif cargo["status"] != "ok":
        code = max(code, EXIT_FINDINGS)
    return envelope("check", ok=code == EXIT_OK, translation=translation, cargo=cargo), code


def verify_doc(entries: list[dict[str, Any]], ladder: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """The `verify` document: per-function verdicts plus a summary; exit 4 when a rung fails."""
    from python2rust.verify.ladder import LEVELS, verify_summary

    files = ladder["files"]
    summary = {**summarize(entries), **verify_summary(files, ladder["level"])}
    wanted = LEVELS[: LEVELS.index(ladder["level"]) + 1]
    # parse/check/clippy/test failures are "does not compile" (exit 4); an unformatted file is exit 1
    hard = [r for r in wanted if r != "fmt"]
    failed = any(fl["rungs"][r]["status"] == "fail" for fl in files for r in hard)
    failed = failed or any(
        fn["rungs"].get(r) == "fail" for fl in files for fn in fl["functions"] for r in hard
    )
    soft = any(fl["rungs"][r]["status"] == "fail" for fl in files for r in wanted if r == "fmt")
    unverified = any(r["status"] == "unverified" for fl in files for r in fl["rungs"].values())
    code = exit_code(entries)
    if failed and code != EXIT_INTERNAL:
        code = EXIT_COMPILE
    elif (unverified or soft) and code == EXIT_OK:
        code = EXIT_FINDINGS
    brief = {e["file"]: e["status"] for e in entries}
    for fl in files:
        fl["translation_status"] = brief.get(fl["file"], "n/a")
    doc = envelope(
        "verify",
        ok=code == EXIT_OK,
        level=ladder["level"],
        rungs=list(wanted),
        tools=ladder["tools"],
        summary=summary,
        files=files,
    )
    doc.update({k: ladder[k] for k in ("equiv", "judged", "spot_check") if k in ladder})
    return doc, code


# --- todos --------------------------------------------------------------------------------------


def todos_doc(
    entries: list[dict[str, Any]], *, only_review: bool = False, include_patched: bool = False
) -> tuple[dict[str, Any], int]:
    """Open TODOs (plus patched ones with `include_patched`; patched needs_review ones with only_review)."""

    def wanted(t: dict[str, Any]) -> bool:
        if only_review and not t["needs_review"]:
            return False
        return t["state"] == "open" or include_patched or only_review

    todos = [t for e in entries for t in e["todos"] if wanted(t)]
    problems = [
        {"file": e["file"], "status": e["status"], "error": e["error"]}
        for e in entries
        if e["status"] in ("error", "internal_error")
    ]
    code = exit_code(entries)
    return (
        envelope("todos", ok=code == EXIT_OK, count=len(todos), todos=todos, failed_files=problems),
        code,
    )


# --- coverage -----------------------------------------------------------------------------------


def coverage_doc(
    entries: list[dict[str, Any]], ladder: dict[str, Any] | None = None
) -> tuple[dict[str, Any], int]:
    """Corpus metrics. With a `ladder` result the headline is `functions_check_clean`.

    functions_check_clean = functions with Rust output, no todo!() left, passing `cargo check`.
    Without a ladder (or without cargo) it is null: "no TODO" is reported separately and is never
    presented as the headline.
    """
    from python2rust.verify.ladder import verify_summary

    totals = summarize(entries)
    if ladder is not None:
        totals.update(verify_summary(ladder["files"], ladder["level"]))
    else:
        totals.update(
            functions_translated=None, functions_check_pass=None, functions_check_clean=None,
            functions_unverified=None, functions_check_clean_pct=None,
        )  # fmt: skip
    by_kind = Counter(t["kind"] for e in entries for t in e["todos"] if t["state"] == "open")
    by_todo_code = Counter(t["code"] for e in entries for t in e["todos"] if t["state"] == "open")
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
        level=ladder["level"] if ladder else None,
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


def _pct_text(part: int | None, whole: int, unverified: str = "n/a (not verified)") -> str:
    if part is None:
        return unverified
    return f"{part} / {whole} ({round(100.0 * part / whole, 1) if whole else 100.0}%)"


def coverage_markdown(doc: dict[str, Any]) -> str:
    t = doc["totals"]
    lines = [
        "| metric | value |",
        "|---|---:|",
        f"| files | {t['files']} |",
        f"| files with no remaining translation findings | {t['files_clean']} |",
        f"| files with unchecked behavior and no open TODOs | {t['files_not_clean']} |",
        f"| files with open TODOs | {t['files_with_todos']} |",
        f"| files failed | {t['files_failed']} |",
        f"| **functions check-clean** (Rust output, no todo!(), passes `cargo check`) | {_pct_text(t['functions_check_clean'], t['functions_total'])} |",
        f"| functions with Rust output and no todo!() | {_pct_text(t['functions_translated'], t['functions_total'], str(t['functions_no_todo']) + ' (core count)')} |",
        f"| models without a TODO | {t['models_no_todo']} / {t['models_total']} |",
        f"| open TODOs | {t['todo_count']} |",
        f"| TODOs patched | {t['todos_patched']} |",
        f"| TODOs needing review | {t['needs_review_count']} |",
        f"| drift notes (Rust may behave differently from Python, even if it compiles) | {t['drift_count']} |",
    ]
    if doc["todos_by_construct"]:
        lines += ["", "| construct | open TODOs |", "|---|---:|"]
        lines += [f"| {k} | {v} |" for k, v in doc["todos_by_construct"].items()]
    if t["drift_by_code"]:
        codes = getattr(get_core(), "DIAGNOSTIC_CODES", {})
        lines += ["", "| drift code | places | what may differ |", "|---|---:|---|"]
        for code, n in t["drift_by_code"].items():
            what = codes.get(code, "").removeprefix("Drift: ").replace("|", "\\|")
            lines.append(f"| {code} | {n} | {what} |")
    return "\n".join(lines) + "\n"


def run_translate(
    sources: list[Source],
    config_path: str | None,
    *,
    fmt: bool = True,
    vendor_runtime: bool = False,
    project: str | None = None,
    skip: frozenset[str] = frozenset(),
    per_file: bool = False,
    builtin_errors: str | None = None,
) -> list[dict[str, Any]]:
    """Translate every source with one shared config; raises UsageError for a bad config.

    `project` is the directory whose `.python2rust/patches/` overlay is applied (None: no overlay).
    """
    get_core()  # a missing core is exit 3, not a per-file failure
    config = load_config(
        config_path, fmt=fmt, vendor_runtime=vendor_runtime, builtin_errors=builtin_errors
    )
    store = PatchStore(project, gate_allowlist(config_path)) if project is not None else None
    try:
        return translate_sources(sources, config, store=store, skip=skip, per_file=per_file)
    except ImportError as exc:  # the core itself is broken
        raise InternalError(f"cannot load the translator core: {exc}") from exc
