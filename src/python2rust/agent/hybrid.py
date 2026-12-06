"""4-stage token-efficient hybrid porting loop (`python2rust go`).

Philosophy — maximize mechanical leverage, minimize LLM tokens:
  Stage 0 (0 tokens):     Mechanical AST->IR->Rust transpile + deterministic rustc `AutofixFixer`.
  Stage 1 (low tokens):   Function-scoped compile & `todo!()` repair (`agent/loop.py`), with
                          persistent project rules injected so the model never repeats mistakes.
  Stage 2 (low tokens):   Parity repair (`--parity bytewise | technical`). Runs unit equivalence
                          (`--run-python`) and/or whole-app black-box `replay` (`--replay-dir`).
                          When a case fails, sends ONLY the offending function + compact minimal
                          diffs (never whole files or full response bodies), repairs it, and rolls
                          back any patch that regresses compile or parity.
  Stage 3 (low tokens):   Parity-gated AI idiom cleanup (`--cleanup`). Runs BeautifulRust + Axum
                          static `review` on the crate, skips clean functions completely (0 tokens),
                          and refactors ONLY flagged functions — rolling back automatically if a
                          cleanup breaks `cargo check`, introduces new findings, or breaks parity.

Every run reports exact leverage telemetry: mechanical lines generated at 0 tokens vs AI-touched
functions/lines and tokens spent per stage.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from python2rust.agent import agents, idiom_review, loop, port
from python2rust.agent.fixers import SYSTEM_PROMPT as REPAIR_SYSTEM_PROMPT
from python2rust.agent.patches import (
    PatchStore,
    function_span,
    gate,
    gate_allowlist,
    replace_function_body,
    sha,
)
from python2rust.cli import inputs, ops
from python2rust.errors import EXIT_COMPILE, EXIT_FINDINGS, EXIT_OK, UsageError
from python2rust.verify import check, ladder, replay
from python2rust.verify.equiv.compare import load_profile
from python2rust.workflow import rules as project_rules

PARITY_REPAIR_SYSTEM = (
    REPAIR_SYSTEM_PROMPT
    + "\n- Focus ONLY on fixing the reported parity divergence while keeping every passing case intact."
)

CLEANUP_SYSTEM = """\
You refactor ONE already-working Rust function to resolve specific BeautifulRust/Axum static review findings.
Rules:
- Preserve exact runtime behaviour (every passing test and parity case must keep passing).
- Output ONLY the replacement function BODY between outer braces. Do not repeat the signature or add commentary.
- Fix ONLY the listed findings (avoid unnecessary clones, eliminate unwrap/expect/panic, avoid blocking I/O in async fn, avoid holding sync locks across .await, keep error handling typed).
- Do not introduce todo!, unimplemented!, panic!, unwrap(), expect(), #[allow], or unsafe.
Reply with exactly one ```rust fenced block containing the body, or a JSON object {"replacement": "<body>"}.\
"""

# Findings that require changing a function signature (and its callers), so a body-only patch
# cannot resolve them; reported separately under `cleanup.signature_findings`.
_SIGNATURE_ONLY_RULES = frozenset(
    {"BR-SHARED-LEAK", "AXUM-EXTRACTOR-ORDER", "AXUM-LARGE-ERR", "BR-BOOL-PARAM", "BR-ANYHOW-API"}
)


@dataclass
class HybridOptions:
    parity: str = "technical"  # "bytewise" | "technical"
    cleanup: bool = False
    review_profile: str = "application"
    run_python: bool = False
    equiv_inputs: int = 30
    equiv_timeout: float = 5.0
    replay_dir: Path | None = None
    replay_url: str | None = None
    replay_cmd: Sequence[str] | None = None
    replay_normalizers: Sequence[str] = ()
    float_tolerance: float | None = None
    side_effect_cmd: str | None = None
    max_parity_rounds: int = 2
    max_cleanup_functions: int = 10
    budget: loop.Budget = field(default_factory=loop.Budget)
    escalate_after: int = 2
    patience: int = 2
    workers: int = 4
    offline: bool = False
    timeout: float = 300.0
    target_dir: str | None = None
    fmt: bool = True
    vendor_runtime: bool = False


def _total_lines(files: Sequence[port.FileState]) -> int:
    return sum(len(f.current()[0].splitlines()) for f in files)


def _line_delta(old_body: str, new_body: str) -> int:
    old_lines = old_body.strip().splitlines()
    new_lines = new_body.strip().splitlines()
    same = sum(1 for a, b in zip(old_lines, new_lines, strict=False) if a.strip() == b.strip())
    return max(len(old_lines), len(new_lines)) - same


def _find_function_by_name(
    ws: port.CrateWorkspace,
    fn_name: str,
    *,
    file_hint: str | None = None,
) -> tuple[port.FileState, str, str] | None:
    """Locate `(FileState, fid, key)` by function name (optionally narrowed to `file_hint`)."""
    for f in ws.files:
        if file_hint and not (
            f.display == file_hint
            or f.rel == file_hint
            or Path(f.display).name == Path(file_hint).name
        ):
            continue
        for fid, info in f.funcs.items():
            if info["name"] == fn_name or info["name"].endswith(f".{fn_name}"):
                return f, fid, f"{f.display}::{info['name']}"
    return None


def _function_at_rust_line(f: port.FileState, rust_line: int) -> tuple[str, dict[str, Any]] | None:
    rust, smap, _ = f.current()
    for fid, info in f.funcs.items():
        span = function_span(rust, smap, info["start"], info["end"])
        if span is None:
            continue
        start, _b0, b1 = span
        start_line = rust.count("\n", 0, start) + 1
        end_line = rust.count("\n", 0, b1) + 1
        if start_line <= rust_line <= end_line:
            return fid, info
    return None


def _build_parity_task(
    f: port.FileState,
    fid: str,
    *,
    parity: str,
    diffs: Sequence[dict[str, Any]],
    signatures: Sequence[str],
    rules: Sequence[str],
    attempt: int,
) -> dict[str, Any]:
    info = f.funcs[fid]
    rust, smap, _ = f.current()
    span = function_span(rust, smap, info["start"], info["end"])
    start, _b0, b1 = span if span else (0, 0, len(rust) - 1)
    fn_rust = rust[start : b1 + 1]
    fn_line = rust.count("\n", 0, start) + 1
    task: dict[str, Any] = {
        "schema_version": 1,
        "kind": "parity-repair",
        "task_id": f"{f.display}::{info['name']}#parity-{attempt}",
        "parity": parity,
        "file": f.display,
        "function": info["name"],
        "python": {"file": f.display, "line": info["start"], "snippet": info["snippet"]},
        "rust": {"line": fn_line, "function": fn_rust},
        "failing_cases": list(diffs[:3]),
        "signatures": list(signatures),
        "project_rules": list(rules),
    }
    lines = [
        f"Parity mode: `{parity}` ({'exact bytewise match' if parity == 'bytewise' else 'technical/functional equivalence'}).",
        f"Python function ({f.display}:{info['start']}):",
        "```python",
        info["snippet"],
        "```",
        "",
        "Current Rust function (signature stays; output body only):",
        "```rust",
        fn_rust,
        "```",
        "",
        "Compact failing parity cases:",
    ]
    for item in task["failing_cases"]:
        lines.append(f"- {item}")
    if signatures:
        lines += ["", "Signatures used:", "```rust", *signatures, "```"]
    if rules:
        lines += ["", "Project rules (always follow):", *rules]
    lines += ["", "Reply with the repaired function body only."]
    task["system"] = PARITY_REPAIR_SYSTEM
    task["user"] = "\n".join(lines)
    return task


def _build_cleanup_task(
    f: port.FileState,
    fid: str,
    *,
    parity: str,
    findings: Sequence[idiom_review.Finding],
    rules: Sequence[str],
) -> dict[str, Any]:
    info = f.funcs[fid]
    rust, smap, _ = f.current()
    span = function_span(rust, smap, info["start"], info["end"])
    start, _b0, b1 = span if span else (0, 0, len(rust) - 1)
    fn_rust = rust[start : b1 + 1]
    fn_line = rust.count("\n", 0, start) + 1
    finding_dicts = [
        {"rule": x.rule, "severity": x.severity, "line": x.line, "message": x.message, "fix": x.fix}
        for x in findings[:8]
    ]
    task: dict[str, Any] = {
        "schema_version": 1,
        "kind": "idiom-cleanup",
        "task_id": f"{f.display}::{info['name']}#cleanup",
        "parity": parity,
        "file": f.display,
        "function": info["name"],
        "rust": {"line": fn_line, "function": fn_rust},
        "findings": finding_dicts,
        "project_rules": list(rules),
    }
    lines = [
        f"Refactor `{info['name']}` ({f.display}) to fix the static review findings below while preserving `{parity}` parity.",
        "",
        "Current Rust function (signature stays; output body only):",
        "```rust",
        fn_rust,
        "```",
        "",
        "Findings to fix:",
    ]
    for fd in finding_dicts:
        lines.append(
            f"- [{fd['rule']}] ({fd['severity']}, line {fd['line']}): {fd['message']} — Fix: {fd['fix']}"
        )
    if rules:
        lines += ["", "Project rules (always follow):", *rules]
    lines += ["", "Reply with the refactored function body only."]
    task["system"] = CLEANUP_SYSTEM
    task["user"] = "\n".join(lines)
    return task


def _run_unit_equiv(
    ws: port.CrateWorkspace,
    *,
    opts: HybridOptions,
    config_path: str | None,
    project: str,
) -> dict[str, Any]:
    """Run unit-level `equiv` over the crate's current files using `--parity`."""
    from python2rust.verify.equiv import EquivOptions

    mods = [
        check.CheckModule(f.display, f.current()[0], f.current()[2], f.python, f.current()[1])
        for f in ws.files
        if ws._mine(f)
    ]
    deps_from = str(ws.crate / "Cargo.toml") if (ws.crate / "Cargo.toml").is_file() else None
    eopts = EquivOptions(
        call_timeout=opts.equiv_timeout,
        inputs=opts.equiv_inputs,
        compare="strict" if opts.parity == "bytewise" else "functional",
        profile=load_profile(config_path),
        backend=None,
        judge_cache=Path(project) / ".python2rust" / "cache" / "judge",
        deps_from=deps_from,
        offline=opts.offline,
        timeout=opts.timeout,
        target_dir=opts.target_dir,
    )
    res = ladder.verify_units(
        mods,
        "equiv",
        deps_from=deps_from,
        offline=opts.offline,
        timeout=opts.timeout,
        target_dir=opts.target_dir,
        equiv=eopts,
    )
    failures: list[dict[str, Any]] = []
    for fdoc in res.get("files") or []:
        for fn in fdoc.get("functions") or []:
            ev = fn.get("equiv")
            if ev in ("failed", "needs-judgement"):
                cases = []
                if fn.get("counterexample"):
                    cases.append(fn["counterexample"])
                cases.extend((fn.get("differences") or [])[:3])
                failures.append(
                    {
                        "file": fdoc.get("file"),
                        "function": fn.get("name"),
                        "status": ev,
                        "cases": cases[:3],
                    }
                )
    return {
        "status": "failed" if failures else "passed",
        "failures": failures,
        "summary": res.get("equiv") or {},
    }


def _check_parity_snapshot(
    ws: port.CrateWorkspace,
    *,
    opts: HybridOptions,
    config_path: str | None,
    project: str,
    replay_fn: Callable[[], dict[str, Any]] | None = None,
    equiv_fn: Callable[[], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Evaluate all configured parity checks (unit equiv and/or whole-app replay)."""
    unit_res: dict[str, Any] | None = None
    replay_res: dict[str, Any] | None = None
    ok = True
    if equiv_fn is not None:
        unit_res = equiv_fn()
        if unit_res.get("failures"):
            ok = False
    elif opts.run_python:
        unit_res = _run_unit_equiv(ws, opts=opts, config_path=config_path, project=project)
        if unit_res.get("failures"):
            ok = False
    if replay_fn is not None:
        replay_res = replay_fn()
        if not replay_res.get("ok", False):
            ok = False
    elif opts.replay_dir is not None:
        replay_res = replay.replay_cases(
            opts.replay_dir,
            url=opts.replay_url,
            cmd=opts.replay_cmd,
            parity=opts.parity,
            normalizers=opts.replay_normalizers,
            float_tolerance=opts.float_tolerance,
            side_effect_cmd=opts.side_effect_cmd,
        )
        if not replay_res.get("ok", False):
            ok = False
    return {"ok": ok, "unit_equiv": unit_res, "replay": replay_res}


def _apply_checked_body(
    ws: port.CrateWorkspace,
    key: str,
    new_body: str,
    *,
    allow: Sequence[str],
    parity_check: Callable[[], bool] | None = None,
    post_check: Callable[[port.FileState], bool] | None = None,
) -> tuple[bool, str]:
    """Validate, stage, compile-check, and optionally parity-check one candidate body; rollback on fail."""
    f, fid = ws._fid(key)
    info = f.funcs[fid]
    violations = gate(new_body, allow)
    if violations:
        return False, "gate rejected: " + "; ".join(v["message"] for v in violations[:2])
    parse_err = ws.validate(key, new_body)
    if parse_err:
        return False, parse_err
    ws.stage(key, new_body)
    rep = ws.check()
    if rep.failures or rep.unattributed:
        ws.unstage(key)
        ws.write()
        return False, "compile regression after edit"
    if post_check is not None and not post_check(f):
        ws.unstage(key)
        ws.write()
        return False, "post-check rejected candidate (did not improve review findings)"
    if parity_check is not None and not parity_check():
        ws.unstage(key)
        ws.write()
        return False, "parity regression: rolled back"
    # Commit into in-memory file state and patch store.
    body = f.staged.pop(fid)
    f.rust, f.smap, f.todos = replace_function_body(
        f.rust, f.smap, f.todos, info["start"], info["end"], body
    )
    ws.write()
    return True, "accepted"


def run_hybrid_loop(
    paths: list[str],
    crate: str,
    *,
    config_path: str | None,
    project: str,
    backend: agents.Backend | None,
    strong_backend: agents.Backend | None = None,
    options: HybridOptions | None = None,
    sources: list[inputs.Source] | None = None,
    only: frozenset[str] | None = None,
    replay_fn: Callable[[], dict[str, Any]] | None = None,
    equiv_fn: Callable[[], dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], int]:
    """Execute the 4-stage token-efficient hybrid porting loop."""
    opts = options or HybridOptions()
    if opts.parity not in replay.PARITY_MODES:
        raise UsageError(
            f"unknown --parity {opts.parity!r}; allowed: {', '.join(replay.PARITY_MODES)}"
        )

    t0 = time.monotonic()
    from python2rust._core import get_core

    get_core()
    if sources is None:
        sources = inputs.collect(paths)
    config = ops.load_config(
        config_path,
        fmt=opts.fmt,
        vendor_runtime=opts.vendor_runtime,
        builtin_errors=ops.WORKFLOW_BUILTIN_ERRORS,
    )
    allow = gate_allowlist(config_path)
    store = PatchStore(project, allow)
    files, _stats = port.translate_all(sources, config, store, Path(project))
    broken = [f for f in files if f.broken is not None and (only is None or f.display in only)]
    good = [f for f in files if f.broken is None]
    if not good:
        raise UsageError(
            "nothing could be translated: "
            + ("; ".join(f"{f.display}: {f.broken}" for f in broken) or "no module has any code")
        )

    mechanical_lines = _total_lines(good)
    ws = port.CrateWorkspace(
        Path(crate),
        good,
        store,
        offline=opts.offline,
        timeout=opts.timeout,
        target_dir=opts.target_dir,
        only=only,
    )
    notes = ws.scaffold()

    def _rules_for_fn(file: str, function: str) -> list[str]:
        loaded = project_rules.load_rules(
            project, config_path=config_path, file=file, function=function
        )
        return project_rules.format_rules_for_prompt(loaded)

    # --- Stage 0 + Stage 1: Mechanical transpile + autofix + compile/TODO repair ----------------
    from python2rust.agent.fixers import AgentFixer, AutofixFixer

    dry_run = backend is None and strong_backend is None
    fixers: list[loop.Fixer] = [AutofixFixer()]
    if dry_run:
        fixers.append(
            AgentFixer(
                port._NoBackend(),
                "agent",
                max_attempts=opts.escalate_after,
                signatures=ws.signatures,
                rules=lambda f: _rules_for_fn(f.file, f.function),
            )
        )
    if backend is not None:
        fixers.append(
            AgentFixer(
                backend,
                "agent",
                max_attempts=opts.escalate_after,
                signatures=ws.signatures,
                rules=lambda f: _rules_for_fn(f.file, f.function),
            )
        )
    if strong_backend is not None:
        fixers.append(
            AgentFixer(
                strong_backend,
                "agent-strong",
                max_attempts=opts.escalate_after,
                signatures=ws.signatures,
                rules=lambda f: _rules_for_fn(f.file, f.function),
            )
        )

    # Snapshot function bodies before Stage 1 to measure exact AI lines touched.
    before_bodies: dict[str, str] = {}
    for f in good:
        rust, smap, _ = f.current()
        for _fid, info in f.funcs.items():
            span = function_span(rust, smap, info["start"], info["end"])
            if span:
                before_bodies[f"{f.display}::{info['name']}"] = rust[span[1] : span[2]]

    stage1_res = loop.run(
        ws,
        fixers,
        budget=opts.budget,
        escalate_after=opts.escalate_after,
        patience=opts.patience,
        workers=opts.workers,
        allow=allow,
        dry_run=dry_run,
    )
    tokens_by_stage = {
        "mechanical": 0,
        "compile_repair": stage1_res.tokens,
        "parity_repair": 0,
        "cleanup": 0,
    }
    remaining_budget = (
        None if opts.budget.tokens is None else max(0, opts.budget.tokens - stage1_res.tokens)
    )
    ai_touched_fns: set[str] = set()
    ai_touched_lines = 0
    for f in good:
        rust, smap, _ = f.current()
        for _fid, info in f.funcs.items():
            key = f"{f.display}::{info['name']}"
            span = function_span(rust, smap, info["start"], info["end"])
            if span and key in before_bodies:
                now_body = rust[span[1] : span[2]]
                if now_body != before_bodies[key]:
                    ai_touched_fns.add(key)
                    ai_touched_lines += _line_delta(before_bodies[key], now_body)
                    before_bodies[key] = now_body

    # --- Stage 2: Parity repair (unit equiv and/or whole-app replay) ----------------------------
    parity_enabled = (
        opts.run_python
        or opts.replay_dir is not None
        or replay_fn is not None
        or equiv_fn is not None
    )
    parity_stage: dict[str, Any] = {
        "enabled": parity_enabled,
        "mode": opts.parity,
        "ok": True,
        "rounds": [],
        "tasks": [],
    }
    active_backend = backend or strong_backend
    if parity_enabled and stage1_res.status == "converged":
        snap = _check_parity_snapshot(
            ws,
            opts=opts,
            config_path=config_path,
            project=project,
            replay_fn=replay_fn,
            equiv_fn=equiv_fn,
        )
        parity_stage["initial_ok"] = snap["ok"]
        parity_stage["ok"] = snap["ok"]
        for rnd in range(1, opts.max_parity_rounds + 1):
            if snap["ok"]:
                break
            targets: list[tuple[port.FileState, str, str, list[dict[str, Any]]]] = []
            # Collect failing functions from unit equiv.
            for item in (snap.get("unit_equiv") or {}).get("failures") or []:
                found = _find_function_by_name(
                    ws, str(item["function"]), file_hint=item.get("file")
                )
                if found:
                    f_obj, fid, key = found
                    targets.append((f_obj, fid, key, list(item.get("cases") or [])))
            # Collect failing functions mapped by replay cases (`function` field).
            for r_case in (snap.get("replay") or {}).get("results") or []:
                if r_case.get("ok"):
                    continue
                fn_hint = r_case.get("function")
                if fn_hint:
                    found = _find_function_by_name(ws, str(fn_hint))
                    if found:
                        f_obj, fid, key = found
                        targets.append(
                            (f_obj, fid, key, [{"case": r_case["name"], "diffs": r_case["diffs"]}])
                        )

            if not targets:
                parity_stage["rounds"].append(
                    {
                        "round": rnd,
                        "repaired": [],
                        "rejected": [],
                        "note": "no failing case mapped to a function",
                    }
                )
                break

            repaired: list[str] = []
            rejected: list[dict[str, str]] = []
            for f_obj, fid, key, diffs in targets:
                if remaining_budget is not None and remaining_budget <= 0:
                    notes.append("token budget reached before parity repair finished")
                    break
                rules_lines = _rules_for_fn(f_obj.display, f_obj.funcs[fid]["name"])
                dummy_failure = loop.Failure(
                    key=key,
                    file=f_obj.display,
                    function=f_obj.funcs[fid]["name"],
                    python=f_obj.funcs[fid]["snippet"],
                    python_line=f_obj.funcs[fid]["start"],
                    rust=f_obj.current()[0],
                    rust_line=1,
                )
                task = _build_parity_task(
                    f_obj,
                    fid,
                    parity=opts.parity,
                    diffs=diffs,
                    signatures=ws.signatures(dummy_failure),
                    rules=rules_lines,
                    attempt=rnd,
                )
                if active_backend is None:
                    parity_stage["tasks"].append(task)
                    continue
                done = active_backend.complete("parity-repair", task, task["system"], task["user"])
                tokens_by_stage["parity_repair"] += done.tokens
                if remaining_budget is not None:
                    remaining_budget = max(0, remaining_budget - done.tokens)
                cand_body = agents.parse_patch(done.text)
                if not cand_body:
                    rejected.append({"key": key, "reason": "empty patch from backend"})
                    continue
                old_body = before_bodies.get(key, "")
                accepted, reason = _apply_checked_body(ws, key, cand_body, allow=allow)
                if accepted:
                    repaired.append(key)
                    ai_touched_fns.add(key)
                    ai_touched_lines += _line_delta(old_body, cand_body)
                    before_bodies[key] = cand_body
                    store.save(
                        fid,
                        cand_body,
                        {
                            "kind": "function-body",
                            "file": f_obj.display,
                            "function": f_obj.funcs[fid]["name"],
                            "python_snippet_sha256": sha(f_obj.funcs[fid]["snippet"]),
                            "status": "unverified",
                            "author": f"go:parity:{active_backend.name}",
                            "verified_level": "check",
                            "note": f"parity repair ({opts.parity})",
                        },
                    )
                else:
                    rejected.append({"key": key, "reason": reason})

            parity_stage["rounds"].append(
                {"round": rnd, "repaired": repaired, "rejected": rejected}
            )
            if active_backend is None or not repaired:
                break
            snap = _check_parity_snapshot(
                ws,
                opts=opts,
                config_path=config_path,
                project=project,
                replay_fn=replay_fn,
                equiv_fn=equiv_fn,
            )
            parity_stage["ok"] = snap["ok"]

        parity_stage["snapshot"] = snap

    # --- Stage 3: Parity-gated AI Idiom Cleanup (`--cleanup`) -----------------------------------
    cleanup_stage: dict[str, Any] = {
        "enabled": opts.cleanup,
        "profile": opts.review_profile,
        "findings_before": 0,
        "findings_after": 0,
        "cleaned": [],
        "rolled_back": [],
        "tasks": [],
        "signature_findings": [],
    }
    if opts.cleanup and stage1_res.status == "converged":
        ws.write()
        src_dir = ws.crate / "src"
        initial_review = idiom_review.review_paths([src_dir], profile=opts.review_profile)
        cleanup_stage["findings_before"] = int(initial_review["finding_count"])

        # Group body-fixable findings by (FileState, fid) — clean functions are skipped at 0 tokens!
        # Signature-level findings cannot be fixed by a body-only patch, so surface them separately.
        by_fn: dict[str, tuple[port.FileState, str, list[idiom_review.Finding]]] = {}
        for raw_finding in initial_review["findings"]:
            if raw_finding["rule"] in _SIGNATURE_ONLY_RULES:
                cleanup_stage["signature_findings"].append(raw_finding)
                continue
            f_path = Path(raw_finding["file"]).resolve()
            match_file = next(
                (f for f in ws.files if ws._mine(f) and (src_dir / f.rel).resolve() == f_path),
                None,
            )
            if match_file is None:
                continue
            located = _function_at_rust_line(match_file, int(raw_finding["line"]))
            if located is None:
                continue
            fid, info = located
            key = f"{match_file.display}::{info['name']}"
            finding_obj = idiom_review.Finding(**raw_finding)
            if key not in by_fn:
                by_fn[key] = (match_file, fid, [finding_obj])
            else:
                by_fn[key][2].append(finding_obj)

        for key in sorted(by_fn)[: opts.max_cleanup_functions]:
            f_obj, fid, fn_findings = by_fn[key]
            if remaining_budget is not None and remaining_budget <= 0:
                notes.append("token budget reached before cleanup finished")
                break
            rules_lines = _rules_for_fn(f_obj.display, f_obj.funcs[fid]["name"])
            task = _build_cleanup_task(
                f_obj,
                fid,
                parity=opts.parity,
                findings=fn_findings,
                rules=rules_lines,
            )
            if active_backend is None:
                cleanup_stage["tasks"].append(task)
                continue
            done = active_backend.complete("idiom-cleanup", task, task["system"], task["user"])
            tokens_by_stage["cleanup"] += done.tokens
            if remaining_budget is not None:
                remaining_budget = max(0, remaining_budget - done.tokens)
            cand_body = agents.parse_patch(done.text)
            if not cand_body:
                cleanup_stage["rolled_back"].append({"key": key, "reason": "empty patch"})
                continue

            file_before_count = int(
                idiom_review.review_paths([src_dir / f_obj.rel], profile=opts.review_profile)[
                    "finding_count"
                ]
            )

            def _review_improved(
                target_file: port.FileState, _file_before: int = file_before_count
            ) -> bool:
                target_path = src_dir / target_file.rel
                after = idiom_review.review_paths([target_path], profile=opts.review_profile)
                return int(after["finding_count"]) < _file_before

            def _parity_holds() -> bool:
                if not parity_enabled:
                    return True
                res = _check_parity_snapshot(
                    ws,
                    opts=opts,
                    config_path=config_path,
                    project=project,
                    replay_fn=replay_fn,
                    equiv_fn=equiv_fn,
                )
                return bool(res["ok"])

            old_body = before_bodies.get(key, "")
            accepted, reason = _apply_checked_body(
                ws,
                key,
                cand_body,
                allow=allow,
                parity_check=_parity_holds,
                post_check=_review_improved,
            )
            if accepted:
                cleanup_stage["cleaned"].append(key)
                ai_touched_fns.add(key)
                ai_touched_lines += _line_delta(old_body, cand_body)
                before_bodies[key] = cand_body
            else:
                cleanup_stage["rolled_back"].append({"key": key, "reason": reason})

        final_review = idiom_review.review_paths([src_dir], profile=opts.review_profile)
        cleanup_stage["findings_after"] = int(final_review["finding_count"])

    # --- Assemble leverage report and exit code -------------------------------------------------
    total_tokens = sum(tokens_by_stage.values())
    denom = max(mechanical_lines, 1)
    mechanical_pct = round(max(0.0, 100.0 * (denom - min(ai_touched_lines, denom)) / denom), 1)
    elapsed = round(time.monotonic() - t0, 2)

    all_ok = stage1_res.status == "converged" and (not parity_enabled or bool(parity_stage["ok"]))
    if all_ok:
        code = EXIT_OK
    elif stage1_res.report.unattributed or any(
        f.errors for f in stage1_res.report.failures.values()
    ):
        code = EXIT_COMPILE
    else:
        code = EXIT_FINDINGS

    doc = ops.envelope(
        "go",
        ok=code == EXIT_OK,
        status="converged"
        if all_ok
        else ("parity_failed" if stage1_res.status == "converged" else stage1_res.status),
        crate=crate,
        parity=opts.parity,
        dry_run=dry_run,
        sends_data=active_backend is not None,
        stages={
            "compile_repair": {
                "status": stage1_res.status,
                "rounds": stage1_res.rounds,
                "cargo_checks": ws.checks,
                "tasks": stage1_res.tasks,
            },
            "parity_repair": parity_stage,
            "cleanup": cleanup_stage,
        },
        leverage={
            "mechanical_lines": mechanical_lines,
            "ai_touched_functions": len(ai_touched_fns),
            "ai_touched_lines": ai_touched_lines,
            "mechanical_pct": mechanical_pct,
            "tokens_by_stage": tokens_by_stage,
            "total_tokens": total_tokens,
            "seconds": elapsed,
        },
        notes=notes,
    )
    return doc, code
