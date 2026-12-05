"""CLI wiring for the workflow commands: init, plan, next, done, status."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from python2rust.cli.main import Outcome
from python2rust.errors import UsageError
from python2rust.workflow import interview
from python2rust.workflow import state as workflow

Add = Callable[[str, Callable[[argparse.Namespace], Outcome], str], argparse.ArgumentParser]


def _project_opt(p: argparse.ArgumentParser) -> None:
    p.add_argument("--project", default=".", metavar="DIR", help="project root (default: .)")


def register(add: Add, cargo_opts: Callable[[argparse.ArgumentParser], None]) -> None:
    p = add(
        "init", cmd_init, "the interview: print the questions, or apply answers (python2rust.toml)"
    )
    p.add_argument("--questions", action="store_true", help="print the questions as JSON")
    p.add_argument(
        "--answers", metavar="FILE", help="JSON object {question id: answer}; - for stdin"
    )
    p.add_argument(
        "--answer", action="append", default=[], metavar="ID=VALUE", help="one answer (repeatable)"
    )
    p.add_argument(
        "--defaults", action="store_true", help="take the default for every unanswered question"
    )
    p.add_argument(
        "--force", action="store_true", help="replace an existing python2rust.toml and state"
    )
    _project_opt(p)

    p = add("plan", cmd_plan, "units in dependency order, with size, tests, risks and difficulty")
    p.add_argument(
        "paths",
        nargs="*",
        metavar="SRC",
        help="python files or directories (default: the scope answer)",
    )
    _project_opt(p)

    p = add(
        "next",
        cmd_next,
        "the next unit to port, as a self-contained brief (also refreshes PORTING.md)",
    )
    p.add_argument(
        "--markdown", action="store_true", help="print the brief as markdown (the non-JSON default)"
    )
    _project_opt(p)

    p = add("done", cmd_done, "record a unit as done if the rungs of the chosen output tier pass")
    p.add_argument("unit", metavar="UNIT", help="a unit id from the plan")
    p.add_argument(
        "--reviewed",
        action="store_true",
        help="a human reviewed the queued items (never set it yourself)",
    )
    p.add_argument(
        "--accept-not-clean",
        action="store_true",
        help="a human accepts items the translator counts not clean (a TODO, drift or behaviour it "
        "does not enforce); recorded as a caveat (never set it yourself)",
    )
    p.add_argument(
        "--run-python",
        action="store_true",
        help="allow EXECUTING the user's Python (sandboxed child process) for the equivalence rung; "
        "without it that rung is not run and the unit is recorded at the tier that did run",
    )
    _project_opt(p)
    cargo_opts(p)

    p = add(
        "status", cmd_status, "phase, current unit, blockers, the exact next command, review queue"
    )
    _project_opt(p)


def cmd_init(args: argparse.Namespace) -> Outcome:
    given = bool(args.answers or args.answer or args.defaults)
    if args.questions:
        if given or args.force:
            raise UsageError("--questions only prints the questions; give no answers with it")
        doc = interview.questions_doc()
        lines = []
        for q in doc["questions"]:
            lines.append(
                f"{q['id']}{' [ask the human]' if q['ask_human'] else ''}: {q['question']}"
            )
            lines += [
                f"    {o['value'] or '(empty)'}: {o['label']} - {o['consequence']}"
                for o in q["options"]
            ]
            lines.append(f"    default: {q['default']}")
        return Outcome(doc, 0, "\n".join(lines) + "\n")
    if not given:
        raise UsageError(
            "give --questions, or answers: --answers FILE, --answer id=value, --defaults"
        )
    answers: dict[str, Any] = workflow.load_answers_file(args.answers) if args.answers else {}
    answers |= interview.parse_pairs(args.answer)
    doc, code = workflow.init_apply(args.project, answers, defaults=args.defaults, force=args.force)
    text = "wrote " + ", ".join(doc["files_written"]) + "\n"
    note = "next: " + doc["next_command"]
    for w in doc["warnings"]:
        note += f"\nwarning: {w}"
    if doc["needs_human_confirmation"]:
        note += "\nthese need a human but took the default: " + ", ".join(
            doc["needs_human_confirmation"]
        )
    return Outcome(doc, code, text, note)


def cmd_plan(args: argparse.Namespace) -> Outcome:
    doc, code = workflow.plan_project(args.project, args.paths)
    lines = [
        f"{u['order']:>3}  {u['id']}  {u['difficulty']['level']}({u['difficulty']['score']})  "
        f"no-todo {u['coverage']['no_todo_pct']}%  tests {len(u['tests'])}  deps {len(u['depends_on'])}"
        for u in doc["units"]
    ]
    s = doc["summary"]
    note = f"{s['units']} unit(s) from {s['modules']} module(s), {s['cycles']} cycle(s); wrote .python2rust/plan.json"
    for w in doc["warnings"]:
        note += f"\nwarning: {w}"
    for bad in doc["unparsable"]:
        note += f"\nerror: {bad['file']}: {bad['error']}"
    return Outcome(doc, code, "\n".join(lines) + ("\n" if lines else ""), note)


def cmd_next(args: argparse.Namespace) -> Outcome:
    doc, code = workflow.next_unit(args.project)
    unit = doc["unit"]["id"] if doc["unit"] else None
    return Outcome(doc, code, doc["markdown"], f"next unit: {unit}" if unit else "no unit left")


def cmd_done(args: argparse.Namespace) -> Outcome:
    cargo = {
        "deps_from": args.deps_from,
        "offline": args.offline,
        "timeout": args.timeout,
        "target_dir": args.target_dir,
    }
    doc, code = workflow.done_unit(
        args.project,
        args.unit,
        reviewed=args.reviewed,
        run_python=args.run_python,
        accept_not_clean=args.accept_not_clean,
        **cargo,
    )
    if doc["recorded"]:
        text = f"done: {args.unit} (tier {doc['tier']}, asked for {doc['requested_tier']})\n"
    else:
        text = "".join(
            f"missing: {m['rung']}: {m['file']}: {m['reason']}\n" for m in doc["missing"]
        )
    note = "".join(f"not verified: {n['rung']}: {n['reason']}\n" for n in doc["not_verified"])
    note += f"next: {doc['next_command']}" if doc["next_command"] else "all units are done"
    return Outcome(doc, code, text, note)


def cmd_status(args: argparse.Namespace) -> Outcome:
    doc, code = workflow.status_project(args.project)
    p = doc["progress"]
    lines = [f"phase: {doc['phase']}", f"current unit: {doc['current_unit'] or '-'}"]
    lines += [f"units: {p['units_done']}/{p['units_total']} done"]
    lines += [f"blocker: {b}" for b in doc["blockers"]]
    lines += [f"open question: {q['id']}: {q['question']}" for q in doc["open_questions"]]
    lines += [f"next: {doc['next_command'] or '-'}"]
    return Outcome(doc, code, "\n".join(lines) + "\n")
