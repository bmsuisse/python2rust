"""`python2rust port SRC -o CRATE`: translate, compile, repair, in one command.

The impure half of the repair loop (`loop.py` is the pure engine): it translates with a content-hash
cache, keeps the Rust of every file in memory, writes the crate, runs ONE `cargo check` per round for
the whole crate, groups the errors by function through the source maps, and commits accepted
function-body fixes to the patch overlay so a re-translate (or the next project) re-uses them.
Nothing is sent anywhere unless an agent backend was chosen explicitly.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from python2rust import __version__
from python2rust._core import core_name, get_core
from python2rust.agent import agents, loop
from python2rust.agent.fixers import AgentFixer, AutofixFixer, signatures_for
from python2rust.agent.patches import (
    STATE_DIR,
    PatchStore,
    apply_overlay,
    function_span,
    gate_allowlist,
    py_function_ids,
    replace_function_body,
    sha,
)
from python2rust.cli import inputs, ops
from python2rust.errors import EXIT_COMPILE, EXIT_FINDINGS, EXIT_OK, UsageError
from python2rust.verify import check, ladder
from python2rust.workflow import project as scoping
from python2rust.workflow import rules as project_rules

MARKER = check.TREE_MARKER


@dataclass
class FileState:
    display: str
    rel: str  # path of the .rs file below the crate's src/ (posix)
    python: str
    rust: str  # committed text (overlay applied)
    smap: list[dict[str, Any]] | None
    todos: list[dict[str, Any]]
    funcs: dict[str, dict[str, Any]]  # fnid -> {name, start, end, snippet}
    staged: dict[str, str] = field(default_factory=dict)  # fnid -> body, replayed over `rust`
    broken: str | None = None  # why this file could not be translated
    required_crates: dict[str, Any] | None = None  # from the translation

    def current(self) -> tuple[str, list[dict[str, Any]] | None, list[dict[str, Any]]]:
        rust, smap, todos = self.rust, self.smap, self.todos
        for fid in sorted(self.staged):
            info = self.funcs[fid]
            rust, smap, todos = replace_function_body(
                rust, smap, todos, info["start"], info["end"], self.staged[fid]
            )
        return rust, smap, todos


class CrateWorkspace:
    """The crate on disk plus the Rust of every file; implements `loop.Workspace`."""

    def __init__(
        self, crate: Path, files: list[FileState], store: PatchStore, *,
        offline: bool = False, timeout: float = 300, target_dir: str | None = None,
        only: frozenset[str] | None = None,
    ):  # fmt: skip
        self.crate, self.files, self.store = crate, files, store
        # with `only`, the whole project is in the crate but only these files are repaired
        self.only = only
        self.foreign_errors = 0
        self.unverified: dict[str, dict[str, str]] = {}  # model fixes saved this run (id -> what)
        self.offline, self.timeout, self.target_dir = offline, timeout, target_dir
        self.by_name = {f.display: f for f in files}
        self.checks = 0
        self.cargo_note: str | None = None

    # -- disk ------------------------------------------------------------------------------------

    def scaffold(self) -> list[str]:
        """Create Cargo.toml / lib.rs when the crate has none; returns notes."""
        notes: list[str] = []
        self.crate.mkdir(parents=True, exist_ok=True)
        manifest = self.crate / "Cargo.toml"
        if not manifest.exists():
            deps, dep_notes = check.default_dependencies()
            if os.environ.get(check.NO_DEFAULT_DEPS_ENV) == "1":
                deps, dep_notes = {}, []
            deps = check.with_required_crates(
                deps,
                [
                    check.CheckModule(f.display, "", required_crates=f.required_crates)
                    for f in self.files
                ],
            )
            name = "".join(c if c.isalnum() else "_" for c in self.crate.resolve().name) or "ported"
            lines = [
                "[package]",
                f'name = "{name}"',
                'version = "0.1.0"',
                'edition = "2024"',
                "",
                "[dependencies]",
            ]
            lines += [
                f"{check._toml_key(k)} = {check._toml_value(v)}" for k, v in sorted(deps.items())
            ]
            lines += ["", "[workspace]", ""]
            manifest.write_text("\n".join(lines), encoding="utf-8")
            notes += ["created Cargo.toml with the default dependency table", *dep_notes]
        return notes

    def write(self) -> None:
        src = self.crate / "src"
        src.mkdir(parents=True, exist_ok=True)
        lib_text, footers = check.module_tree([f.rel for f in self.files])
        for f in self.files:
            rust = f.current()[0] + footers.get(f.rel, "")
            path = src / f.rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(rust, encoding="utf-8")
        lib = src / "lib.rs"
        if not lib.exists() or lib.read_text(encoding="utf-8").startswith(MARKER):
            lib.write_text(lib_text, encoding="utf-8")

    # -- loop.Workspace --------------------------------------------------------------------------

    def check(self) -> loop.Report:
        self.checks += 1
        self.write()
        run = check.run_in_crate(
            self.crate,
            "check",
            offline=self.offline,
            timeout=self.timeout,
            target_dir=self.target_dir,
        )
        report = loop.Report()
        if run.status != "ran":
            report.unattributed.append(loop.Err(None, run.reason or "cargo did not run"))
            self.cargo_note = run.reason
            return report
        mods, names, units = [], [], []
        for f in self.files:
            rust, smap, todos = f.current()
            mod = check.CheckModule(f.display, rust, todos, f.python, smap)
            mods.append(mod)
            units.append(ladder.Unit(mod))
            names.append(f.rel.removesuffix(".rs"))
        diags = check.diagnostics_from(run.messages, mods, names, suggestions=True)
        if run.returncode and not diags:
            report.unattributed.append(
                loop.Err(None, check.cargo_failure(run, diags) or "cargo failed")
            )
        by_rust = {f"src/{n}.rs": i for i, n in enumerate(names)}
        errors: dict[str, list[loop.Err]] = {}
        self.foreign_errors = 0
        for d in diags:
            i = by_rust.get(d["rust_file"] or "")
            if i is not None and not self._mine(self.files[i]):
                self.foreign_errors += 1  # another unit's: its own port repairs it
                continue
            err = loop.Err(
                d["code"], d["message"], d["rust_line"], d["python_line"],
                tuple(d.get("suggestions", ())),
            )  # fmt: skip
            fn = units[i].fn_of(d["rust_line"]) if i is not None and d["rust_line"] else None
            if i is None or fn is None:
                report.unattributed.append(err)
            else:
                errors.setdefault(f"{self.files[i].display}::{fn}", []).append(err)
        todos: Counter[str] = Counter()
        for f, u in zip(self.files, units, strict=True):
            if not self._mine(f):
                continue
            clean = ladder._strip(u.module.rust).splitlines()
            for n, line in enumerate(clean, 1):
                if not ladder._STUB_CALL.search(line):
                    continue
                if (fn := u.fn_of(n)) and any(i["name"] == fn for i in f.funcs.values()):
                    todos[f"{f.display}::{fn}"] += 1
                else:  # an item-level TODO: no function body to repair, but never "converged"
                    where = f"{f.display}: item-level todo!() at Rust line {n}; fix it with `apply`"
                    report.unattributed.append(loop.Err("TODO", where, n))
        for key in sorted(set(errors) | set(todos)):
            failure = self._failure(key, errors.get(key, []), todos.get(key, 0))
            if failure is not None:
                report.failures[key] = failure
            else:  # cannot locate the function in the Rust: nothing a body fixer can do
                report.unattributed += errors.get(key, [])
        return report

    def _mine(self, f: FileState) -> bool:
        return self.only is None or f.display in self.only

    def _failure(self, key: str, errs: list[loop.Err], todos: int) -> loop.Failure | None:
        display, name = key.split("::", 1)
        f = self.by_name[display]
        info = next((i for i in f.funcs.values() if i["name"] == name), None)
        if info is None:
            return None
        rust, smap, _ = f.current()
        span = function_span(rust, smap, info["start"], info["end"])
        if span is None:
            return None
        start, b0, b1 = span
        written = rust + check.module_tree([x.rel for x in self.files])[1].get(f.rel, "")
        return loop.Failure(
            key=key, file=display, function=name, python=info["snippet"], python_line=info["start"],
            rust=rust[start : b1 + 1], rust_line=rust.count("\n", 0, start) + 1, errors=errs, todos=todos,
            body=rust[b0:b1], file_text=written, body_span=(len(rust[:b0].encode()), len(rust[:b1].encode())),
        )  # fmt: skip

    def _fid(self, key: str) -> tuple[FileState, str]:
        display, name = key.split("::", 1)
        f = self.by_name[display]
        return f, next(fid for fid, i in f.funcs.items() if i["name"] == name)

    def validate(self, key: str, body: str) -> str | None:
        """Parse the function with `body` spliced in (rustfmt reads, it does not compile)."""
        f, fid = self._fid(key)
        info = f.funcs[fid]
        rust, smap, _ = f.current()
        span = function_span(rust, smap, info["start"], info["end"])
        exe = shutil.which("rustfmt")
        if span is None or exe is None:  # nothing to splice into / nothing to parse with
            return None
        start, b0, _ = span
        head = rust[start:b0]
        try:
            done = subprocess.run(
                [exe, "--edition", "2024", "--emit", "stdout"],
                input=f"{head}\n{body.strip()}\n}}\n", capture_output=True, text=True, timeout=60,
            )  # fmt: skip
        except OSError, subprocess.SubprocessError:
            return None
        if done.returncode == 0:
            return None
        msg = next((m for m in done.stderr.splitlines() if m.startswith("error")), "parse error")
        at = re.search(r"<stdin>:(\d+)", done.stderr)
        line = int(at.group(1)) - head.count("\n") - 1 if at else 0
        where = f" (line {line} of the body)" if line >= 1 else ""
        return f"does not parse as a function body{where}: {msg.removeprefix('error: ')}"

    def stage(self, key: str, body: str) -> None:
        f, fid = self._fid(key)
        f.staged[fid] = body

    def unstage(self, key: str) -> None:
        f, fid = self._fid(key)
        f.staged.pop(fid, None)

    def commit(self, key: str, tier: str, note: str) -> None:
        f, fid = self._fid(key)
        body = f.staged.pop(fid)
        info = f.funcs[fid]
        f.rust, f.smap, f.todos = replace_function_body(
            f.rust, f.smap, f.todos, info["start"], info["end"], body
        )
        if tier != "autofix":  # deterministic fixes are cheap to re-derive; models' fixes are kept
            # ... but NOT as accepted: compiling is the only thing the loop established. The fix
            # waits, `unverified`, for the full `apply` pipeline (the project's tests, equivalence
            # where it applies, the whole gate); `translate` does not splice it and `done` refuses
            # the unit until it is promoted
            self.store.save(
                fid, body,
                {
                    "kind": "function-body", "file": f.display, "function": info["name"],
                    "python_snippet_sha256": sha(info["snippet"]), "status": "unverified",
                    "author": f"port:{tier}", "verified_level": "none", "note": note,
                },
            )  # fmt: skip
            self.unverified[fid] = {
                "id": fid, "file": f.display, "function": info["name"],
                "patch_path": (self.store.dir / f"{fid}.rs").as_posix(),
            }  # fmt: skip

    def signatures(self, failure: loop.Failure) -> list[str]:
        return signatures_for(failure, {f.display: f.current()[0] for f in self.files})


# --- translate with a content-hash cache ---------------------------------------------------------


def _cache_key(src: inputs.Source, config: Any, siblings: str = "") -> str:
    # the whole Config (format, vendor_runtime, maps, ...) is part of the key: any change retranslates.
    # In project mode a file's Rust depends on the files it imports, so `siblings` (a digest of every
    # file of the project) is part of the key too.
    parts = [__version__, core_name(), src.display, src.text or "", repr(config), siblings]
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()[:24]


def _project_digests(sources: list[inputs.Source]) -> dict[str, str]:
    """root -> digest of all its files, for the directories that are translated as a project."""
    if not hasattr(get_core(), "translate_project"):
        return {}
    by_root: dict[str, list[inputs.Source]] = {}
    for s in sources:
        if s.root is not None and s.text is not None:
            by_root.setdefault(s.root, []).append(s)
    return {
        root: hashlib.sha256(
            "\x00".join(f"{s.rel}\x01{s.text}" for s in group).encode()
        ).hexdigest()
        for root, group in by_root.items()
        if len(group) > 1
    }


def _translate_missing(
    sources: list[inputs.Source], config: Any, cache_dir: Path, digests: dict[str, str]
) -> dict[str, dict[str, Any]]:
    """Fresh entries for every project that has an uncached file (translated together)."""
    out: dict[str, dict[str, Any]] = {}
    for root, digest in digests.items():
        group = [s for s in sources if s.root == root and s.text is not None]
        if all((cache_dir / f"{_cache_key(s, config, digest)}.json").is_file() for s in group):
            continue
        for s, e in zip(group, ops.translate_sources(group, config, store=None), strict=True):
            out[s.display] = e
    return out


def translate_all(
    sources: list[inputs.Source],
    config: Any,
    store: PatchStore,
    project: Path,
) -> tuple[list[FileState], dict[str, Any]]:
    cache_dir = project / STATE_DIR / "cache" / "translate"
    stats: dict[str, Any] = {
        "cache_hits": 0,
        "cache_misses": 0,
        "overlay_applied": 0,
        "overlay": [],
    }
    files: list[FileState] = []
    digests = _project_digests(sources)
    # a project is translated as a whole (and only if some file of it is not cached)
    fresh = _translate_missing(sources, config, cache_dir, digests)
    for src in sources:
        path = cache_dir / f"{_cache_key(src, config, digests.get(src.root or '', ''))}.json"
        entry: dict[str, Any] | None = None
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
            stats["cache_hits"] += 1
        except OSError, ValueError:
            pass
        if entry is None:
            stats["cache_misses"] += 1
            entry = fresh.get(src.display) or ops.translate_one(src, config, store=None)
            blank = not entry["rust"] and scoping.is_blank(src.text or "")
            if entry["status"] in ("error", "internal_error") or (not entry["rust"] and not blank):
                files.append(_broken(src, entry))
                continue
            cache_dir.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(entry), encoding="utf-8")
        if not entry["rust"]:  # a module with no code (an empty `__init__.py`): nothing to port
            continue
        rust, smap, todos, report = apply_overlay(
            entry["rust"],
            entry["source_map"],
            entry["todos"],
            store,
            src.display,
            frozenset(),
            src.text,
        )
        stats["overlay"] += report
        stats["overlay_applied"] += sum(r["status"] == "applied" for r in report)
        files.append(
            FileState(
                src.display,
                (entry.get("module") or {}).get("crate_path") or ops.rust_path_for(src.rel),
                src.text or "",
                rust,
                smap,
                todos,
                py_function_ids(src.text, src.display),
                required_crates=entry.get("required_crates"),
            )
        )
    return files, stats


def _broken(src: inputs.Source, entry: dict[str, Any]) -> FileState:
    why = entry.get("error") or "; ".join(d["message"] for d in entry["diagnostics"][:3])
    return FileState(
        src.display,
        ops.rust_path_for(src.rel),
        src.text or "",
        "",
        None,
        [],
        {},
        broken=why or "no Rust output",
    )


# --- the command ---------------------------------------------------------------------------------


class _NoBackend:
    """Stands in for the agent in a dry run: it can describe a task but never answers one."""

    name = "none"

    def complete(self, *args: Any, **kwargs: Any) -> agents.Completion:
        raise RuntimeError("no agent backend configured (dry run)")


def port_project(
    paths: list[str],
    crate: str,
    *,
    config_path: str | None,
    project: str,
    backend: agents.Backend | None,
    strong_backend: agents.Backend | None = None,
    budget: loop.Budget,
    escalate_after: int = 2,
    patience: int = 2,
    workers: int = 4,
    offline: bool = False,
    timeout: float = 300,
    target_dir: str | None = None,
    stdin_filename: str = "<stdin>.py",
    fmt: bool = True,
    vendor_runtime: bool = False,
    extra_fixers: Sequence[loop.Fixer] = (),
    sources: list[inputs.Source] | None = None,
    only: frozenset[str] | None = None,
) -> tuple[dict[str, Any], int]:
    """Port `paths` (or the prepared `sources`: a whole workflow project) into the crate `crate`.

    `only` names the files to repair (a unit's); the other sources are still translated, written into
    the crate and compiled with it, so imports between units resolve and `lib.rs` lists every module.
    """
    get_core()
    if sources is None:
        sources = inputs.collect(paths, stdin_filename=stdin_filename)
    config = ops.load_config(
        config_path, fmt=fmt, vendor_runtime=vendor_runtime,
        builtin_errors=ops.WORKFLOW_BUILTIN_ERRORS,
    )  # fmt: skip
    allow = gate_allowlist(config_path)
    store = PatchStore(project, allow)
    relaxed = (
        [
            f"anti-cheat gate rules disabled by [patch_gate] allow in {config_path}: {', '.join(allow)}"
        ]
        if allow
        else []
    )
    files, stats = translate_all(sources, config, store, Path(project))
    broken = [f for f in files if f.broken is not None and (only is None or f.display in only)]
    good = [f for f in files if f.broken is None]
    if not good:
        raise UsageError(
            "nothing could be translated: "
            + ("; ".join(f"{f.display}: {f.broken}" for f in broken) or "no module has any code")
        )
    ws = CrateWorkspace(
        Path(crate), good, store, offline=offline, timeout=timeout, target_dir=target_dir, only=only
    )
    notes = [*relaxed, *ws.scaffold()]

    def _rules_for(failure: loop.Failure) -> list[str]:
        loaded = project_rules.load_rules(
            project, config_path=config_path, file=failure.file, function=failure.function
        )
        return project_rules.format_rules_for_prompt(loaded)

    fixers: list[loop.Fixer] = [AutofixFixer(), *extra_fixers]
    dry_run = backend is None and strong_backend is None and not extra_fixers
    if dry_run:  # no backend: the agent tier exists only to describe the tasks it would send
        fixers.append(
            AgentFixer(
                _NoBackend(),
                "agent",
                max_attempts=escalate_after,
                signatures=ws.signatures,
                rules=_rules_for,
            )
        )
    if backend is not None:
        fixers.append(
            AgentFixer(
                backend,
                "agent",
                max_attempts=escalate_after,
                signatures=ws.signatures,
                rules=_rules_for,
            )
        )
    if strong_backend is not None:
        fixers.append(
            AgentFixer(
                strong_backend,
                "agent-strong",
                max_attempts=escalate_after,
                signatures=ws.signatures,
                rules=_rules_for,
            )
        )
    result = loop.run(
        ws, fixers, budget=budget, escalate_after=escalate_after, patience=patience, workers=workers,
        allow=allow, dry_run=dry_run,
    )  # fmt: skip
    return port_doc(result, ws, stats, broken, notes, crate, backend, strong_backend, dry_run)


def port_doc(
    result: loop.LoopResult, ws: CrateWorkspace, stats: dict[str, Any], broken: list[FileState],
    notes: list[str], crate: str, backend: agents.Backend | None, strong: agents.Backend | None, dry_run: bool,
) -> tuple[dict[str, Any], int]:  # fmt: skip
    rep = result.report
    item_todos = sum(e.code == "TODO" for e in rep.unattributed)
    todos_left = sum(f.todos for f in rep.failures.values()) + item_todos
    compile_errors = (
        sum(len(f.errors) for f in rep.failures.values()) + len(rep.unattributed) - item_todos
    )
    if result.status == "converged":
        code = EXIT_OK
    elif compile_errors:
        code = EXIT_COMPILE
    else:
        code = EXIT_FINDINGS
    fixed: Counter[str] = Counter()
    for r in result.rounds:
        fixed.update(r["fixed"])
    doc = ops.envelope(
        "port",
        ok=code == EXIT_OK,
        status=result.status,
        crate=crate,
        agent=None if backend is None else backend.name,
        dry_run=dry_run,
        sends_data=backend is not None or strong is not None,
        budget_hit=result.budget_hit,
        overlay={"applied": stats["overlay_applied"], "details": stats["overlay"]},
        cache={"hits": stats["cache_hits"], "misses": stats["cache_misses"]},
        rounds=result.rounds,
        totals={
            "files": len(ws.files) + len(broken),
            "files_untranslatable": len(broken),
            "functions_failing": len(rep.failures),
            "todos_left": todos_left,
            "compile_errors": compile_errors,
            "fixed_by_tier": {"overlay": stats["overlay_applied"], **dict(sorted(fixed.items()))},
            "cargo_checks": ws.checks,
            "tokens": result.tokens,
            "seconds": round(result.seconds, 2),
        },
        review_queue=result.review_queue
        + [
            {
                "key": None,
                "function": None,
                "file": f.display,
                "python_line": None,
                "reason": "untranslatable: " + (f.broken or ""),
                "errors": [],
                "todos": 0,
            }
            for f in broken
        ],
        tasks=result.tasks,
        unverified_patches=list(ws.unverified.values()),
        notes=notes
        + (
            [
                f"{len(ws.unverified)} model fix(es) compile but are stored UNVERIFIED "
                "(.python2rust/patches/): `translate` does not apply them and `done` refuses the unit "
                "until each passes `python2rust apply ID --patch PATCH_PATH --unit UNIT` (the "
                "project's tests, equivalence where it applies, the whole anti-cheat gate)"
            ]
            if ws.unverified
            else []
        )
        + ([ws.cargo_note] if ws.cargo_note else [])
        + (
            [
                f"{ws.foreign_errors} compile error(s) in other files of the project are not part of this port"
            ]
            if ws.foreign_errors
            else []
        ),
    )
    return doc, code
