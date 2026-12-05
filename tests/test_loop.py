"""The repair-loop engine with fake workspaces and fake fixers: no cargo, no network, no disk."""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import pytest

from python2rust.agent import loop
from python2rust.agent.loop import Budget, Candidate, Failure, Report


class FakeWorkspace:
    """`bad` maps function key -> remaining badness. Bodies decide the effect of a candidate:
    `good*` fixes it, `better*` removes one problem, anything else changes nothing."""

    def __init__(self, bad: dict[str, int], unattributed: int = 0):
        self.bad = dict(bad)
        self.unattributed = unattributed
        self.staged: dict[str, str] = {}
        self.checks = 0
        self.committed: list[tuple[str, str]] = []
        self.unstaged: list[str] = []

    def _badness(self, key: str) -> int:
        body = self.staged.get(key)
        if body is None:
            return self.bad[key]
        if body.startswith("good"):
            return 0
        if body.startswith("better"):
            return max(self.bad[key] - 1, 0)
        return self.bad[key]

    def check(self) -> Report:
        self.checks += 1
        failures = {}
        for key in sorted(self.bad):
            n = self._badness(key)
            if n:
                errs = [loop.Err("E0000", f"problem {i} in {key}", 1, 1) for i in range(n)]
                failures[key] = Failure(
                    key, "f.py", key, f"def {key}(): ...", 1, f"fn {key}() {{}}", 1, errs, 0, ""
                )
        return Report(failures, [loop.Err(None, "module level")] * self.unattributed)

    def stage(self, key: str, body: str) -> None:
        self.staged[key] = body

    def unstage(self, key: str) -> None:
        self.staged.pop(key, None)
        self.unstaged.append(key)

    def commit(self, key: str, tier: str, note: str) -> None:
        self.bad[key] = self._badness(key)
        self.staged.pop(key, None)
        self.committed.append((key, tier))


@dataclass
class FakeFixer:
    name: str
    answer: Any  # str | callable(Failure) -> str | None
    paid: bool = True
    max_attempts: int | None = None
    est_tokens: int = 100
    tokens: int = 100
    only: set[str] | None = None
    calls: list[str] = field(default_factory=list)
    delay: float = 0.0

    def applicable(self, f: Failure) -> bool:
        return self.only is None or f.key in self.only

    def propose(self, f: Failure, history: Any) -> Candidate | None:
        self.calls.append(f.key)
        if self.delay:
            time.sleep(self.delay * (hash(f.key) % 3))
        body = self.answer(f) if callable(self.answer) else self.answer
        return None if body is None else Candidate(body, self.tokens if self.paid else 0)

    def task(self, f: Failure, history: Any) -> dict[str, Any]:
        return {"fixer": self.name, "function": f.key, "attempt": len(history) + 1}


def run(ws, fixers, **kw):
    kw.setdefault("workers", 1)
    return loop.run(ws, fixers, **kw)


def test_converges_in_one_round_and_logs_it():
    ws = FakeWorkspace({"a": 2, "b": 1, "c": 3})
    agent = FakeFixer("agent", "good body")
    res = run(ws, [agent])
    assert res.status == "converged" and len(res.rounds) == 1
    r = res.rounds[0]
    assert (r["errors_before"], r["errors_after"], r["failing_before"], r["failing_after"]) == (
        6,
        0,
        3,
        0,
    )
    assert r["fixed"] == {"agent": 3} and r["tokens"] == 300 and res.tokens == 300
    assert sorted(k for k, _ in ws.committed) == ["a", "b", "c"]
    assert agent.calls == ["a", "b", "c"]  # key order


def test_cheapest_fixer_first_and_only_failing_functions():
    ws = FakeWorkspace({"a": 1, "b": 1, "ok": 0})
    free = FakeFixer("autofix", "good", paid=False, max_attempts=1, only={"a"}, tokens=0)
    agent = FakeFixer("agent", "good")
    res = run(ws, [free, agent])
    assert res.status == "converged"
    assert free.calls == ["a"] and agent.calls == [
        "b"
    ]  # the model never saw what the free tier fixed
    assert res.rounds[0]["fixed"] == {"agent": 1, "autofix": 1} and res.tokens == 100


def test_escalation_after_k_failed_rounds():
    ws = FakeWorkspace({"a": 1})
    small = FakeFixer("agent", "does nothing")
    strong = FakeFixer("agent-strong", "good")
    res = run(ws, [small, strong], escalate_after=2)
    assert res.status == "converged" and [r["round"] for r in res.rounds] == [1, 2, 3]
    assert small.calls == ["a", "a"] and strong.calls == ["a"]
    assert res.rounds[-1]["fixed"] == {"agent-strong": 1}
    assert res.rounds[0]["rejected"] == 1 and "a" in ws.unstaged


def test_no_progress_stops():
    ws = FakeWorkspace({"a": 2})
    agent = FakeFixer("agent", "nothing useful")
    res = run(ws, [agent], escalate_after=10, patience=2, budget=Budget(iterations=50))
    assert res.status == "no_progress" and len(res.rounds) == 2
    assert [r["errors_after"] for r in res.rounds] == [2, 2]
    assert res.review_queue and res.review_queue[0]["function"] == "a"


def test_partial_progress_is_progress():
    ws = FakeWorkspace({"a": 3})
    agent = FakeFixer("agent", "better one more")
    res = run(ws, [agent], escalate_after=10, patience=1, budget=Budget(iterations=10))
    assert res.status == "converged" and [r["errors_after"] for r in res.rounds] == [2, 1, 0]


def test_exhausted_when_every_fixer_gave_up():
    ws = FakeWorkspace({"a": 1, "b": 1})
    res = run(ws, [FakeFixer("agent", None, max_attempts=1)], patience=9)
    assert res.status == "exhausted" and {q["function"] for q in res.review_queue} == {"a", "b"}
    assert all(q["reason"] == "all fixers exhausted" for q in res.review_queue)


def test_iteration_budget():
    ws = FakeWorkspace({"a": 5})
    res = run(ws, [FakeFixer("agent", "better")], budget=Budget(iterations=2), escalate_after=9)
    assert res.status == "budget" and res.budget_hit == "iterations" and len(res.rounds) == 2


def test_token_budget_is_checked_before_dispatch():
    ws = FakeWorkspace({"a": 1, "b": 1, "c": 1})
    agent = FakeFixer("agent", "good", est_tokens=100)
    res = run(ws, [agent], budget=Budget(tokens=250))
    # two calls fit the estimate, the third does not; the next round has nothing affordable left
    assert agent.calls == ["a", "b"] and res.status == "budget" and res.budget_hit == "tokens"
    assert res.tokens == 200 and set(res.report.failures) == {"c"}


def test_seconds_budget_with_an_injected_clock():
    ticks = iter(range(0, 1000, 10))
    ws = FakeWorkspace({"a": 9})
    res = run(
        ws,
        [FakeFixer("agent", "better")],
        budget=Budget(iterations=50, seconds=25),
        clock=lambda: next(ticks),
        escalate_after=9,
    )
    assert res.status == "budget" and res.budget_hit == "seconds"


def test_anti_cheat_gate_rejects_before_staging():
    ws = FakeWorkspace({"a": 1})
    answers = iter(['todo!("later")', "x.unwrap()", "good"])
    agent = FakeFixer("agent", lambda f: next(answers), max_attempts=5)
    res = run(ws, [agent], budget=Budget(iterations=5), patience=5)
    assert res.status == "converged"
    assert [r["gate_rejected"] for r in res.rounds] == [1, 1, 0]
    assert ws.committed == [("a", "agent")] and ws.unstaged == []  # cheats were never staged


def test_gate_allow_list_lets_a_token_through():
    ws = FakeWorkspace({"a": 1})
    res = run(ws, [FakeFixer("agent", "good x.unwrap()")], allow=["unwrap("])
    assert res.status == "converged" and res.rounds[0]["gate_rejected"] == 0


def test_candidate_that_is_not_better_is_rolled_back_and_rechecked():
    ws = FakeWorkspace({"a": 1, "b": 1})
    agent = FakeFixer("agent", lambda f: "good" if f.key == "a" else "no change", max_attempts=1)
    res = run(ws, [agent], patience=5)
    assert ws.unstaged == ["b"] and ws.committed == [("a", "agent")]
    assert ws.checks == 3  # initial, after staging, after the rollback
    assert res.rounds[0]["fixed"] == {"agent": 1} and res.rounds[0]["rejected"] == 1


def test_a_crashing_fixer_is_a_failed_attempt_not_a_crash():
    ws = FakeWorkspace({"a": 1})

    def boom(f):
        raise RuntimeError("backend down")

    res = run(ws, [FakeFixer("agent", boom, max_attempts=1)], patience=5)
    assert res.status == "exhausted"


def test_dry_run_lists_paid_tasks_and_sends_nothing():
    ws = FakeWorkspace({"a": 1, "b": 1})
    free = FakeFixer("autofix", "good", paid=False, max_attempts=1, only={"a"}, tokens=0)
    agent = FakeFixer("agent", "good")
    res = run(ws, [free, agent], dry_run=True)
    assert res.status == "dry_run" and agent.calls == []
    assert [t["function"] for t in res.tasks] == [
        "b"
    ]  # `a` was fixed locally, only `b` would be sent
    assert free.calls == ["a"]


def test_unattributed_errors_keep_the_run_from_converging():
    ws = FakeWorkspace({"a": 1}, unattributed=1)
    res = run(ws, [FakeFixer("agent", "good")])
    assert res.status == "exhausted" and any(
        q["reason"] == "unattributed" for q in res.review_queue
    )


@pytest.mark.parametrize("workers", [1, 4, 16])
def test_parallel_rounds_are_deterministic(workers):
    bad = {f"f{i:02d}": 1 + i % 3 for i in range(20)}

    def answer(f: Failure) -> str:
        return "good" if int(f.key[1:]) % 2 == 0 else "better"

    base_ws, ws = FakeWorkspace(bad), FakeWorkspace(bad)
    base = run(
        base_ws,
        [FakeFixer("agent", answer, delay=0.001)],
        escalate_after=9,
        budget=Budget(iterations=10),
        workers=1,
    )
    res = run(
        ws,
        [FakeFixer("agent", answer, delay=0.001)],
        escalate_after=9,
        budget=Budget(iterations=10),
        workers=workers,
    )
    assert res.rounds == base.rounds and res.status == base.status
    assert ws.committed == base_ws.committed
    assert Counter(res.rounds[0]["fixed"]) == Counter(base.rounds[0]["fixed"])
