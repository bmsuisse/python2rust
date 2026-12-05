"""The repair loop behind `python2rust port`: a pure engine with injectable fixers.

One round: check the whole crate once, group the errors by function, give each failing function to
the cheapest fixer that still applies, vet every candidate on its own (anti-cheat gate, brace balance,
the workspace's parse check), stage the survivors, check once more, and keep a candidate only if its
own function is clean afterwards and nothing got worse anywhere else. A failure that cannot be pinned
on one function (a syntax error, a new unattributed error, a new error in an untouched function) rolls
the staged candidates back and settles them again in halves, so one bad candidate can neither hide the
errors of the others nor ride along with them. Nothing here touches the
disk, cargo or the network: the `Workspace` and the `Fixer`s are injected, so tests drive it with
fakes. Fixers are tried in cost order (stored fix, deterministic autofix, small model, strong model);
a function moves to the next fixer after its attempts at one are used up and is retired to the review
queue when none is left.
"""

from __future__ import annotations

import re
import time
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Protocol

from python2rust.agent.patches import (
    constant_body_violations,
    constant_body_warnings,
    gate,
    strip_noise,
)


@dataclass(frozen=True)
class Err:
    """A compiler error attributed to a function (`suggestions` are rustc edits: byte spans)."""

    code: str | None
    message: str
    rust_line: int | None = None
    python_line: int | None = None
    suggestions: tuple[dict[str, Any], ...] = ()


@dataclass
class Failure:
    """A function that does not verify: it has compile errors and/or an open `todo!()`."""

    key: str  # "<file>::<function>"
    file: str
    function: str
    python: str  # the Python function's source
    python_line: int
    rust: str  # the Rust function as generated (with any applied patches)
    rust_line: int
    errors: list[Err] = field(default_factory=list)
    todos: int = 0
    body: str = ""  # text between the function's outer braces
    # for deterministic autofix: the module text and the body's byte span inside it
    file_text: str = ""
    body_span: tuple[int, int] = (0, 0)

    @property
    def badness(self) -> int:
        return len(self.errors) + self.todos


@dataclass
class Report:
    failures: dict[str, Failure] = field(default_factory=dict)
    unattributed: list[Err] = field(default_factory=list)  # errors outside any function

    @property
    def total(self) -> int:
        return sum(f.badness for f in self.failures.values()) + len(self.unattributed)


@dataclass
class Candidate:
    body: str
    tokens: int = 0
    note: str = ""


@dataclass
class Attempt:
    """What a fixer tried for a function and why it was not kept (fed back to later fixers)."""

    fixer: str
    outcome: (
        str  # no-candidate | gate | invalid | still-failing | not-better | breaks-other | error
    )
    detail: str = ""
    body: str = ""
    errors: list[Err] = field(default_factory=list)


class Fixer(Protocol):
    name: str  # tier name in the round log: overlay | autofix | agent | agent-strong
    paid: bool  # costs tokens / leaves the machine
    max_attempts: int | None  # per function; None = the loop's escalate_after
    est_tokens: int

    def applicable(self, f: Failure) -> bool: ...
    def propose(self, f: Failure, history: Sequence[Attempt]) -> Candidate | None: ...
    def task(self, f: Failure, history: Sequence[Attempt]) -> dict[str, Any]:
        """The exact request that would be sent (used by the dry run)."""
        ...


class Workspace(Protocol):
    def validate(self, key: str, body: str) -> str | None:
        """Why `body` is not a function body that parses in place (None: it parses)."""
        ...

    def check(self) -> Report: ...
    def stage(self, key: str, body: str) -> None: ...
    def unstage(self, key: str) -> None: ...
    def commit(self, key: str, tier: str, note: str) -> None: ...


@dataclass
class Budget:
    iterations: int = 8
    tokens: int | None = None
    seconds: float | None = None


def brace_problem(body: str) -> str | None:
    """Why the braces of `body` do not balance (comments, strings and chars do not count), or None."""
    depth = 0
    for n, line in enumerate(strip_noise(body).splitlines(), 1):
        for c in line:
            depth += (c == "{") - (c == "}")
            if depth < 0:
                return f"unbalanced braces: a closing brace on line {n} has no opening brace"
    return f"unbalanced braces: {depth} opening brace(s) never closed" if depth else None


def _shape(msg: str) -> str:
    return re.sub(r"\d+", "#", msg)  # line numbers move when a body above grows or shrinks


def _loose(r: Report) -> dict[str, tuple[int, str]]:
    """Errors a single function cannot own: unattributed ones and failures without a rustc code."""
    out: dict[str, tuple[int, str]] = {}
    errs = [e for f in r.failures.values() for e in f.errors if e.code is None] + r.unattributed
    for e in errs:
        n, _ = out.get(_shape(e.message), (0, e.message))
        out[_shape(e.message)] = (n + 1, e.message)
    return out


def _crate_problem(after: Report, before: Report, own: set[str]) -> tuple[str, str] | None:
    """Why `after` (the staged functions `own` applied) is worse than `before` in a way that no single
    staged function's own errors explain: a new error without a rustc code (a syntax error aborts
    the whole crate), a new unattributed error, or more problems in a function nobody staged.
    Returns (attempt outcome, detail)."""
    for key, f in sorted(after.failures.items()):
        was = before.failures[key].badness if key in before.failures else 0
        if key not in own and f.badness > was:
            return (
                "breaks-other",
                f"it breaks {f.function}: {f.errors[0].message if f.errors else 'a new todo!()'}",
            )
    old = _loose(before)
    for shape, (n, message) in sorted(_loose(after).items()):
        if n > old.get(shape, (0, ""))[0]:
            return "invalid", f"it breaks the crate: {message}"
    return None


@dataclass
class _State:
    tier: int = 0
    used: int = 0
    history: list[Attempt] = field(default_factory=list)
    retired: str | None = None


@dataclass
class LoopResult:
    status: str  # converged | exhausted | budget | no_progress | dry_run
    rounds: list[dict[str, Any]]
    report: Report
    review_queue: list[dict[str, Any]]
    tokens: int
    seconds: float
    tasks: list[dict[str, Any]]
    budget_hit: str | None = None


def run(
    ws: Workspace,
    fixers: Sequence[Fixer],
    *,
    budget: Budget | None = None,
    escalate_after: int = 2,
    patience: int = 2,
    workers: int = 4,
    allow: Sequence[str] = (),
    dry_run: bool = False,
    clock: Callable[[], float] = time.monotonic,
    start_round: int = 0,
) -> LoopResult:
    budget = budget or Budget()
    t0 = clock()
    state: dict[str, _State] = {}
    rounds: list[dict[str, Any]] = []
    tasks: list[dict[str, Any]] = []
    listed: set[tuple[str, str]] = set()
    tokens = 0
    stall = 0
    report = ws.check()
    status, budget_hit = "converged", None

    def limit(f: Fixer) -> int:
        return f.max_attempts if f.max_attempts is not None else escalate_after

    while True:
        if not report.failures:
            status = "converged" if not report.unattributed else "exhausted"
            break
        if len(rounds) >= budget.iterations:
            status, budget_hit = "budget", "iterations"
            break
        if budget.seconds is not None and clock() - t0 >= budget.seconds:
            status, budget_hit = "budget", "seconds"
            break
        if budget.tokens is not None and tokens >= budget.tokens:
            status, budget_hit = "budget", "tokens"
            break

        # 1. pick the cheapest applicable fixer for every active failing function
        jobs: list[tuple[str, Fixer]] = []
        reserved = 0
        for key in sorted(report.failures):
            f, st = report.failures[key], state.setdefault(key, _State())
            while (
                st.retired is None and st.tier < len(fixers) and not fixers[st.tier].applicable(f)
            ):
                st.tier, st.used = st.tier + 1, 0
            if st.retired is None and st.tier >= len(fixers):
                st.retired = "no fixer applies" if not st.history else "all fixers exhausted"
            if st.retired is not None:
                continue
            fx = fixers[st.tier]
            if (
                fx.paid
                and budget.tokens is not None
                and tokens + reserved + fx.est_tokens > budget.tokens
            ):
                continue  # cannot afford this one; may still afford a cheaper one later
            reserved += fx.est_tokens if fx.paid else 0
            jobs.append((key, fx))
        if not jobs:
            status = (
                "exhausted" if all(s.retired for s in state.values()) or not state else "budget"
            )
            budget_hit = "tokens" if status == "budget" else None
            break
        if dry_run:
            paid = [(k, fx) for k, fx in jobs if fx.paid]
            for key, fx in paid:
                if (key, fx.name) not in listed:
                    listed.add((key, fx.name))
                    tasks.append(fx.task(report.failures[key], state[key].history))
            jobs = [(k, fx) for k, fx in jobs if not fx.paid]
            if not jobs:
                status = "dry_run"
                break

        # 2. run the fixers (bounded pool; results are consumed in key order => deterministic)
        def call(job: tuple[str, Fixer], current: Report = report) -> tuple[Candidate | None, str]:
            key, fx = job
            try:
                return fx.propose(current.failures[key], state[key].history), ""
            except Exception as exc:  # a failing backend must not kill the loop
                return None, f"{type(exc).__name__}: {exc}"

        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            outcomes = list(pool.map(call, jobs))

        before = report
        entry: dict[str, Any] = {
            "round": start_round + len(rounds) + 1,
            "errors_before": before.total,
            "failing_before": len(before.failures),
            "tasks": len(jobs),
            "fixed": Counter(),
            "rejected": 0,
            "gate_rejected": 0,
            "invalid": 0,
            "gate_warnings": 0,
            "tokens": 0,
        }
        staged: list[tuple[str, Fixer, Candidate]] = []
        failed: list[tuple[str, Fixer, Attempt]] = []
        for (key, fx), (cand, error) in zip(jobs, outcomes, strict=True):
            if cand is not None:
                tokens += cand.tokens
                entry["tokens"] += cand.tokens
            if cand is None:
                failed.append(
                    (key, fx, Attempt(fx.name, "error" if error else "no-candidate", error))
                )
                continue
            sig = before.failures[key]
            # an unbalanced body is reported as `invalid` below, not as a gate verdict
            violations = [
                v
                for v in gate(cand.body, allow)
                if v["token"] != "structure" or not brace_problem(cand.body)
            ]
            # a body that is only a constant and ignores what the Python uses is a placeholder, as
            # in `apply`: it compiles, which is exactly why it is not accepted
            violations += constant_body_violations(cand.body, sig.rust, sig.python, allow)
            if violations:
                entry["gate_rejected"] += 1
                v = violations[0]
                failed.append(
                    (key, fx, Attempt(fx.name, "gate", f"{v['token']}: {v['message']}", cand.body))
                )
                continue
            if reason := brace_problem(cand.body) or ws.validate(key, cand.body):
                entry["invalid"] += 1
                failed.append((key, fx, Attempt(fx.name, "invalid", reason, cand.body)))
                continue
            entry["gate_warnings"] += len(constant_body_warnings(cand.body, sig.rust, sig.python))
            ws.stage(key, cand.body)
            staged.append((key, fx, cand))

        # 3. check all staged candidates once; keep a candidate only if its function is clean and
        #    nothing else got worse. A failure nobody can own rolls back and settles in halves.
        stale = False  # the crate on disk still holds a candidate that was rolled back

        def settle(
            group: list[tuple[str, Fixer, Candidate]],
            base: Report,
            checked: Report | None = None,
            entry: dict[str, Any] = entry,
            failed: list[tuple[str, Fixer, Attempt]] = failed,
        ) -> Report:
            """Decide `group` against `base` (the committed state); returns the committed state."""
            nonlocal stale
            if checked is None:
                for key, _, cand in group:
                    ws.stage(key, cand.body)
                checked, stale = ws.check(), False
            problem = _crate_problem(checked, base, {key for key, _, _ in group})
            if problem and len(group) > 1:
                for key, _, _ in group:
                    ws.unstage(key)
                mid = len(group) // 2
                for half in (group[:mid], group[mid:]):
                    base = settle(half, base)
                return base
            rejected_any = False
            for key, fx, cand in group:
                now = checked.failures[key].badness if key in checked.failures else 0
                was = base.failures[key].badness if key in base.failures else 0
                if now == 0 and not problem:
                    ws.commit(key, fx.name, cand.note)
                    entry["fixed"][fx.name] += 1
                    state[key].used = 0
                    state[key].history.clear()
                    continue
                ws.unstage(key)
                rejected_any = True
                errs = list(checked.failures[key].errors) if key in checked.failures else []
                if problem:
                    entry["invalid" if problem[0] == "invalid" else "rejected"] += 1
                    attempt = Attempt(fx.name, problem[0], problem[1], cand.body, errs)
                else:
                    entry["rejected"] += 1
                    left = f"{now} problem(s) of {was} left"
                    outcome = "still-failing" if now < was else "not-better"
                    attempt = Attempt(fx.name, outcome, left, cand.body, errs)
                failed.append((key, fx, attempt))
            if problem:  # the only candidate was rolled back: the report is still `base`
                stale = True
                return base
            if rejected_any:
                checked, stale = ws.check(), False
            return checked

        after = settle(staged, before, ws.check()) if staged else before
        if stale:  # leave the crate as committed, not as the last rejected trial wrote it
            after = ws.check()

        # 4. escalate / retire functions whose attempt did not stick
        tier_changed = False
        for key, fx, attempt in failed:
            st = state[key]
            st.history.append(attempt)
            st.used += 1
            if st.used >= limit(fx):
                st.tier, st.used = st.tier + 1, 0
                tier_changed = True
                if st.tier >= len(fixers):
                    st.retired = "all fixers exhausted"
        entry["errors_after"] = after.total
        entry["failing_after"] = len(after.failures)
        entry["fixed"] = dict(sorted(entry["fixed"].items()))
        rounds.append(entry)
        progress = sum(entry["fixed"].values()) > 0 or after.total < before.total
        report = after
        stall = 0 if progress or tier_changed else stall + 1
        if stall >= patience:
            status = "no_progress"
            break
        if dry_run and not progress and not tier_changed:
            status = "dry_run"
            break

    review: list[dict[str, Any]] = [
        {
            "key": k,
            "function": report.failures[k].function,
            "file": report.failures[k].file,
            "python_line": report.failures[k].python_line,
            "reason": s.retired or status,
            "errors": [e.message for e in report.failures[k].errors][:5],
            "todos": report.failures[k].todos,
        }
        for k, s in sorted(state.items())
        if k in report.failures
    ]
    review += [
        {
            "key": None,
            "function": None,
            "file": None,
            "python_line": e.python_line,
            "reason": "unattributed",
            "errors": [e.message],
            "todos": 0,
        }
        for e in report.unattributed
    ]
    return LoopResult(status, rounds, report, review, tokens, clock() - t0, tasks, budget_hit)
