"""The repair loop behind `python2rust port`: a pure engine with injectable fixers.

One round: check the whole crate once, group the errors by function, give each failing function to
the cheapest fixer that still applies, stage every candidate that passes the anti-cheat gate, check
once more, and keep a candidate only if its function got strictly better. Nothing here touches the
disk, cargo or the network: the `Workspace` and the `Fixer`s are injected, so tests drive it with
fakes. Fixers are tried in cost order (stored fix, deterministic autofix, small model, strong model);
a function moves to the next fixer after its attempts at one are used up and is retired to the review
queue when none is left.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Protocol

from python2rust.agent.patches import constant_body_warnings, gate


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
    outcome: str  # no-candidate | gate | not-better | error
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
    def check(self) -> Report: ...
    def stage(self, key: str, body: str) -> None: ...
    def unstage(self, key: str) -> None: ...
    def commit(self, key: str, tier: str, note: str) -> None: ...


@dataclass
class Budget:
    iterations: int = 8
    tokens: int | None = None
    seconds: float | None = None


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
            violations = gate(cand.body, allow)
            if violations:
                entry["gate_rejected"] += 1
                v = violations[0]
                failed.append(
                    (key, fx, Attempt(fx.name, "gate", f"{v['token']}: {v['message']}", cand.body))
                )
                continue
            sig = before.failures[key]
            entry["gate_warnings"] += len(constant_body_warnings(cand.body, sig.rust, sig.python))
            ws.stage(key, cand.body)
            staged.append((key, fx, cand))

        # 3. one check for all staged candidates; keep only strict improvements
        after = before
        if staged:
            after = ws.check()
            rejected_any = False
            for key, fx, cand in staged:
                now = after.failures[key].badness if key in after.failures else 0
                if now < before.failures[key].badness:
                    ws.commit(key, fx.name, cand.note)
                    entry["fixed"][fx.name] += 1
                    state[key].used = 0
                    state[key].history.clear()
                else:
                    ws.unstage(key)
                    rejected_any = True
                    entry["rejected"] += 1
                    errs = after.failures[key].errors if key in after.failures else []
                    failed.append(
                        (key, fx, Attempt(fx.name, "not-better", cand.note, cand.body, list(errs)))
                    )
            if rejected_any:
                after = ws.check()  # the committed state, without the rejected candidates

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
