"""The agent-first workflow: init -> plan -> (next -> work -> done)* with `status` always available.

State lives in `.python2rust/state.json` (answers, phase, completed units) and `.python2rust/plan.json`;
`python2rust.toml` holds the configuration derived from the answers. Every function returns
`(document, exit code)`, the same JSON the CLI prints and the MCP tools return.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from python2rust import __version__
from python2rust.agent import finish
from python2rust.cli.ops import envelope
from python2rust.errors import EXIT_FINDINGS, EXIT_OK, UsageError
from python2rust.workflow import brief, interview, planner
from python2rust.workflow import project as scoping

STATE_DIR = ".python2rust"
TOML = "python2rust.toml"
PHASES = ("init needed", "plan needed", "porting", "verifying", "complete")
# What a recorded unit actually achieved, lowest first. `output_tier` (draft/verified/production) is
# what the human asked for; the recorded `tier` says which rungs really passed.
TIERS = ("compiled", "tested", "verified", "production")


def achieved_tier(rungs: dict[str, str]) -> str:
    """compiled: cargo check; tested: plus clippy and cargo test; verified: Rust and Python gave the
    same output (`equiv` ran and passed); production: all of it."""
    ok = {r for r, status in rungs.items() if status == "pass"}
    if "equiv" in ok:
        return "production" if {"clippy", "test"} <= ok else "verified"
    return "tested" if {"clippy", "test"} <= ok else "compiled"


# --- files --------------------------------------------------------------------------------------


def project_root(project: str) -> Path:
    root = Path(project).resolve()
    if not root.is_dir():
        raise UsageError(f"project directory does not exist: {project}")
    return root


def _read(path: Path, hint: str) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise UsageError(f"{path} is unreadable ({exc}); {hint}") from exc
    if not isinstance(doc, dict):
        raise UsageError(f"{path} is not a JSON object; {hint}")
    return doc


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _write_json(path: Path, doc: dict[str, Any]) -> None:
    _write(path, json.dumps(doc, indent=2, ensure_ascii=False) + "\n")


def load_state(root: Path) -> dict[str, Any] | None:
    return _read(root / STATE_DIR / "state.json", "fix it or re-run `python2rust init --force`")


def load_plan(root: Path) -> dict[str, Any] | None:
    return _read(root / STATE_DIR / "plan.json", "re-run `python2rust plan`")


def _need_state(root: Path) -> dict[str, Any]:
    state = load_state(root)
    if state is None:
        raise UsageError(
            "this project is not initialised: run `python2rust init --questions --json`, ask the human, "
            "then `python2rust init --answers FILE`"
        )
    return state


def _need_plan(root: Path) -> dict[str, Any]:
    plan = load_plan(root)
    if plan is None:
        raise UsageError("there is no plan yet: run `python2rust plan --json`")
    return plan


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def phase_of(state: dict[str, Any] | None, plan: dict[str, Any] | None) -> str:
    if state is None:
        return "init needed"
    if plan is None:
        return "plan needed"
    pending = [u for u in plan["order"] if u not in state["done"]]
    if not pending:
        return "complete"
    return "verifying" if pending[0] in state["attempts"] else "porting"


def _save_state(root: Path, state: dict[str, Any], plan: dict[str, Any] | None) -> None:
    state["phase"] = phase_of(state, plan)
    _write_json(root / STATE_DIR / "state.json", state)


# --- init ---------------------------------------------------------------------------------------


def load_answers_file(path: str) -> dict[str, Any]:
    try:
        text = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
        doc = json.loads(text)
    except (OSError, ValueError) as exc:
        raise UsageError(f"cannot read answers file {path}: {exc}") from exc
    if not isinstance(doc, dict):
        raise UsageError(f"answers file {path} must hold one JSON object {{id: value}}")
    return doc


def init_apply(
    project: str,
    given: dict[str, Any],
    *,
    defaults: bool = False,
    force: bool = False,
    human: bool = True,
) -> tuple[dict[str, Any], int]:
    """Write the answers, preserving user-only execution choices on the MCP path."""
    root = project_root(project)
    exist = [p for p in (TOML, f"{STATE_DIR}/state.json") if (root / p).exists()]
    if exist and not force:
        raise UsageError(
            f"already initialised: {', '.join(exist)} exist(s). Nothing was changed; pass --force to "
            "replace the answers and config (units already marked done are kept)"
        )
    old = load_state(root) if exist else None
    if not human:
        if "run_python" in given:
            raise UsageError(
                "the answer 'run_python' cannot be set through this interface: it is the user's "
                "consent to execute their code. Leave it out (it stays 'no'); the user sets it with "
                "`python2rust init --answer run_python=yes --force` in a terminal"
            )
        prior = old["answers"] if old else {}
        for key in ("agent_cmd", "model"):
            if key in given:
                raise UsageError(
                    f"the answer {key!r} must be set by the user with `python2rust init`"
                )
        if given.get("backend", "none") != "none":
            raise UsageError("the answer 'backend' must be set by the user with `python2rust init`")
        if (
            given.get("equivalence") == "functional-judge"
            and prior.get("equivalence") != "functional-judge"
        ):
            raise UsageError(
                "the 'functional-judge' mode must be enabled by the user with `python2rust init`"
            )
        given = {
            **given,
            "run_python": prior.get("run_python", "no"),
            "backend": prior.get("backend", "none"),
        }
        for key in ("agent_cmd", "model"):
            if key in prior and interview.applies(interview.BY_ID[key], given):
                given[key] = prior[key]
    values, sources = interview.resolve(given, defaults=defaults)
    state = {
        "schema_version": 1, "tool_version": __version__,
        "created": old["created"] if old else _now(), "phase": "plan needed",
        "answers": values, "answer_sources": sources,
        "done": old["done"] if old else {}, "attempts": {}, "current": None,
    }  # fmt: skip
    _write(root / TOML, interview.render_toml(values))
    plan = load_plan(root) if old else None
    _save_state(root, state, plan)
    confirm = [i for i, s in sources.items() if s == "default" and interview.BY_ID[i]["ask_human"]]
    doc = envelope(
        "init", mode="apply", ok=True, project=str(root), files_written=[TOML, f"{STATE_DIR}/state.json"],
        answers=values, answer_sources=sources, needs_human_confirmation=confirm,
        warnings=interview.warnings_for(values), kept_done=sorted(state["done"]),
        next_command="python2rust plan --json" if plan is None else "python2rust status --json",
    )  # fmt: skip
    return doc, EXIT_OK


# --- plan ---------------------------------------------------------------------------------------


def plan_project(project: str, paths: list[str]) -> tuple[dict[str, Any], int]:
    root = project_root(project)
    state = _need_state(root)
    a = state["answers"]
    scope = [Path(p).resolve() for p in paths] or [(root / s).resolve() for s in a["scope"]]
    config = root / TOML
    doc = planner.build_plan(root, scope, a, str(config) if config.is_file() else None)
    orphans = sorted(set(state["done"]) - set(doc["order"]))
    if orphans:
        doc["warnings"].append(f"completed unit(s) no longer in the plan: {', '.join(orphans)}")
    _write_json(root / STATE_DIR / "plan.json", doc)
    state["current"] = state["current"] if state["current"] in doc["order"] else None
    state["attempts"] = {k: v for k, v in state["attempts"].items() if k in doc["order"]}
    _save_state(root, state, doc)
    return doc, EXIT_OK if doc["ok"] else EXIT_FINDINGS


# --- next ---------------------------------------------------------------------------------------


def next_unit(project: str) -> tuple[dict[str, Any], int]:
    root = project_root(project)
    state, plan = _need_state(root), _need_plan(root)
    a = state["answers"]
    by_id = {u["id"]: u for u in plan["units"]}
    pending = [i for i in plan["order"] if i not in state["done"]]
    brief.refresh_porting(root, plan, a)
    if not pending:
        state["current"] = None
        _save_state(root, state, plan)
        text = "All units are done. Run `python2rust status --json` for the review queue.\n"
        doc = envelope(
            "next", ok=True, complete=True, unit=None, remaining=0, decisions=[], mapping_notes=None,
            open_questions=[], commands=[], acceptance=[], porting_md=brief.PORTING, markdown=text,
        )  # fmt: skip
        return doc, EXIT_OK
    state["current"] = pending[0]
    _save_state(root, state, plan)
    b = brief.build(by_id[pending[0]], a, root, len(pending))
    return envelope("next", ok=True, complete=False, **b), EXIT_OK


# --- done ---------------------------------------------------------------------------------------


def unit_scope_args(project: str, unit_id: str) -> tuple[Path, dict[str, Any], dict[str, Any]]:
    """(project root, plan, unit) for `--unit UNIT` on the commands that work on the whole project."""
    root = project_root(project)
    _need_state(root)
    plan = _need_plan(root)
    return root, plan, scoping.unit_of(plan, unit_id)


def done_unit(
    project: str,
    unit_id: str,
    *,
    reviewed: bool = False,
    run_python: bool = False,
    accept_not_clean: bool = False,
    **cargo: Any,
) -> tuple[dict[str, Any], int]:
    """Judge and maybe record a unit. Python is executed only when `run_python` is true, which only
    the CLI's `--run-python` sets, and only if the user's answers also allow it."""
    root = project_root(project)
    state, plan = _need_state(root), _need_plan(root)
    unit = scoping.unit_of(plan, unit_id)
    a = state["answers"]
    r = finish.verify_unit(
        root, plan, unit, a, run_python=run_python, accept_not_clean=accept_not_clean, **cargo
    )
    ok = not r["missing"]
    tier = achieved_tier(r["rungs"]) if ok else None
    if ok:
        state["done"][unit_id] = {
            "at": _now(), "tier": tier, "requested_tier": a["output_tier"],
            "level": r["level"], "rungs": r["rungs"],
            "not_verified": r["not_verified"], "caveats": r["caveats"],
            "review_pending": [] if reviewed else r["review_pending"], "reviewed": reviewed,
        }  # fmt: skip
        state["attempts"].pop(unit_id, None)
    else:
        state["attempts"][unit_id] = {"at": _now(), "missing": len(r["missing"])}
    _save_state(root, state, plan)
    doc = envelope(
        "done", ok=ok, unit=unit_id, recorded=ok, tier=tier, requested_tier=a["output_tier"],
        reviewed=reviewed,
        next_command=_next_command(root, state, plan), **r,
    )  # fmt: skip
    return doc, EXIT_OK if ok else EXIT_FINDINGS


# --- status -------------------------------------------------------------------------------------


def _next_command(
    root: Path, state: dict[str, Any] | None, plan: dict[str, Any] | None
) -> str | None:
    p = phase_of(state, plan)
    if state is None or plan is None or p == "complete":
        return {
            "init needed": "python2rust init --questions --json",
            "plan needed": "python2rust plan --json",
        }.get(p)
    if p == "verifying":
        first = next(u for u in plan["order"] if u not in state["done"])
        return brief.done_command(first, state["answers"])
    return "python2rust next --json"


def _stale(root: Path, plan: dict[str, Any]) -> list[str]:
    def digest(rel: str) -> str | None:
        try:
            return hashlib.sha256((root / rel).read_text(encoding="utf-8").encode()).hexdigest()
        except OSError, UnicodeDecodeError:
            return None

    return [rel for rel, sha in plan["files_sha256"].items() if digest(rel) != sha]


def status_project(project: str) -> tuple[dict[str, Any], int]:
    root = project_root(project)
    state, plan = load_state(root), load_plan(root)
    a = state["answers"] if state else {}
    done = state["done"] if state else {}
    blockers: list[str] = []
    warnings: list[str] = []
    if state and not (root / TOML).is_file():
        blockers.append(f"{TOML} is missing: re-run `python2rust init --force`")
    if state and shutil.which("cargo") is None:
        blockers.append("cargo is not on PATH: no unit can be verified, so `done` will refuse")
    units = plan["units"] if plan else []
    pending = [u["id"] for u in units if u["id"] not in done]
    for uid, att in (state["attempts"] if state else {}).items():
        blockers.append(
            f"`done {uid}` was refused: {att['missing']} item(s) missing; run it for the list"
        )
    queue = [
        {**t, "unit": u["id"], "state": "planned"}
        for u in units if u["id"] not in done
        for t in u["coverage"]["needs_review_todos"]
    ] + [
        {**t, "unit": uid, "state": t["state"] if t["state"] == "judged" else "awaiting-human"}
        for uid, rec in sorted(done.items()) for t in rec["review_pending"]
    ]  # fmt: skip
    below = sorted(uid for uid, rec in done.items() if rec.get("not_verified"))
    for uid in below:
        rec = done[uid]
        missing = ", ".join(n["rung"] for n in rec["not_verified"])
        redo = brief.done_command(uid, a) if brief.needs_equiv(a) else None
        warnings.append(
            f"unit {uid} is recorded as '{rec.get('tier')}', below the requested "
            f"'{rec.get('requested_tier', a.get('output_tier'))}': {missing} did not run. "
            + (f"Run `{redo}`" if redo else "The user answered run_python=no, so it cannot run")
        )
    waiting = sorted(uid for uid, rec in done.items() if rec["review_pending"])
    if waiting:
        blockers.append(f"{len(waiting)} unit(s) wait for a human review: {', '.join(waiting)}")
    if plan and (stale := _stale(root, plan)):
        warnings.append(
            f"{len(stale)} source file(s) changed since the plan: re-run `python2rust plan`"
        )
    open_q = [
        {k: interview.BY_ID[i][k] for k in ("id", "question", "why_it_matters", "default")}
        | {
            "answered_with": a[i],
            "how": f"confirm or change: python2rust init --answer {i}=VALUE --force",
        }
        for i, s in (state["answer_sources"] if state else {}).items()
        if s == "default" and interview.BY_ID[i]["ask_human"]
    ]
    p = phase_of(state, plan)
    doc = envelope(
        "status", ok=True, project=str(root), phase=p,
        current_unit=(pending[0] if pending and plan else None), blockers=blockers,
        next_command=_next_command(root, state, plan), open_questions=open_q,
        review_queue={"todos": queue, "units": waiting},
        progress={
            "units_total": len(units), "units_done": len(units) - len(pending),
            "units_pending": len(pending),
            "units_with_caveats": sum(bool(done[u]["caveats"] or done[u]["not_verified"]) for u in done),
            "tier": a.get("output_tier"),
            "units_by_tier": {t: sum(done[u].get("tier") == t for u in done) for t in TIERS},
            "units_below_requested_tier": len(below),
        },
        warnings=warnings,
    )  # fmt: skip
    return doc, EXIT_OK
