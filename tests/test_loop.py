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
    """`bad` maps function key -> remaining compile errors (`todos`: open todo!()s). The staged body
    decides what a candidate does: `good*` fixes the function, `better*` removes one error,
    `much-better*` two, `keeps-todo*`/`adds-todo*` clear the errors but leave one todo!(),
    `good ... breaks X` also adds an error to function X, `syntax*` makes rustc stop at a parse
    error (nothing else is reported; `syntaxfn` attributes it to the function), `noparse*` fails
    validation, anything else changes nothing."""

    def __init__(
        self, bad: dict[str, int], unattributed: int = 0, todos: dict[str, int] | None = None
    ):
        self.bad = dict(bad)
        self.todos = {k: 0 for k in bad} | (todos or {})
        self.unattributed = unattributed
        self.staged: dict[str, str] = {}
        self.checks = 0
        self.committed: list[tuple[str, str]] = []
        self.unstaged: list[str] = []
        self.validated: list[str] = []
        self.staged_ever: list[str] = []

    def _parts(self, key: str) -> tuple[int, int]:
        """(errors, todos) of a function with its staged body (if any)."""
        body, n, t = self.staged.get(key), self.bad[key], self.todos[key]
        if body is None:
            return n, t
        if body.startswith("good"):
            return 0, 0
        if body.startswith("better"):
            return max(n - 1, 0), t
        if body.startswith("much-better"):
            return max(n - 2, 0), t
        if body.startswith(("keeps-todo", "adds-todo")):
            return 0, 1
        return n, t

    def _knock_on(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for body in self.staged.values():
            if " breaks " in body:
                other = body.split(" breaks ")[1].split()[0]
                out[other] = out.get(other, 0) + 1
        return out

    def validate(self, key: str, body: str) -> str | None:
        self.validated.append(key)
        return "does not parse" if body.startswith("noparse") else None

    def check(self) -> Report:
        self.checks += 1
        for key, body in sorted(self.staged.items()):
            if body.startswith("syntaxfn"):  # rustc stops at the parse error, in that function
                err = loop.Err(None, "unexpected closing delimiter: `}`", 1, 1)
                return Report({key: self._failure(key, [err], 0)})
            if body.startswith("syntax"):
                return Report({}, [loop.Err(None, "this file contains an unclosed delimiter")])
        extra = self._knock_on()
        failures = {}
        for key in sorted(self.bad):
            n, t = self._parts(key)
            n += extra.get(key, 0)
            if n or t:
                errs = [loop.Err("E0000", f"problem {i} in {key}", 1, 1) for i in range(n)]
                failures[key] = self._failure(key, errs, t)
        return Report(failures, [loop.Err(None, "module level")] * self.unattributed)

    @staticmethod
    def _failure(key: str, errs: list[loop.Err], todos: int) -> Failure:
        return Failure(
            key, "f.py", key, f"def {key}(): ...", 1, f"fn {key}() {{}}", 1, errs, todos, ""
        )

    def stage(self, key: str, body: str) -> None:
        self.staged[key] = body
        self.staged_ever.append(key)

    def unstage(self, key: str) -> None:
        self.staged.pop(key, None)
        self.unstaged.append(key)

    def commit(self, key: str, tier: str, note: str) -> None:
        body = self.staged[key]
        if " breaks " in body:
            self.bad[body.split(" breaks ")[1].split()[0]] += 1
        self.bad[key], self.todos[key] = self._parts(key)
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
    seen: list[tuple[str, list[str]]] = field(
        default_factory=list
    )  # (key, outcomes of the history)
    last_history: list[loop.Attempt] = field(default_factory=list)

    def applicable(self, f: Failure) -> bool:
        return self.only is None or f.key in self.only

    def propose(self, f: Failure, history: Any) -> Candidate | None:
        self.calls.append(f.key)
        self.seen.append((f.key, [a.outcome for a in history]))
        self.last_history = list(history)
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


def test_exhausted_when_every_fixer_gave_up():
    ws = FakeWorkspace({"a": 1, "b": 1})
    res = run(ws, [FakeFixer("agent", None, max_attempts=1)], patience=9)
    assert res.status == "exhausted" and {q["function"] for q in res.review_queue} == {"a", "b"}
    assert all(q["reason"] == "all fixers exhausted" for q in res.review_queue)


def test_iteration_budget():
    ws = FakeWorkspace({"a": 5})
    res = run(
        ws,
        [FakeFixer("agent", "better")],
        budget=Budget(iterations=2),
        escalate_after=9,
        patience=9,
    )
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
        patience=99,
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


# --- a candidate is vetted alone and accepted only when its own function is clean ----------------


@pytest.mark.parametrize(
    ("body", "ok"),
    [
        ("let x = 1;\nx", True),
        ("let s = \"}{\";\n// } stray\nlet c = '{';\ns.len()", True),
        ("if a {\n    b\n} else {\n    c\n}", True),
        ("if a {\n    b", False),
        ("a }\n}\nfn evil() {", False),  # balanced overall, but it closes the function early
        ("x }", False),
    ],
)
def test_brace_problem_ignores_comments_strings_and_chars(body, ok):
    assert (loop.brace_problem(body) is None) is ok


def test_unbalanced_candidate_is_invalid_and_never_poisons_the_round():
    ws = FakeWorkspace({"a": 1, "b": 1})
    answers = {"a": iter(["good {", "good"]), "b": iter(["good"])}
    agent = FakeFixer("agent", lambda f: next(answers[f.key]))
    res = run(ws, [agent], patience=5)
    assert res.status == "converged"
    first = res.rounds[0]
    assert first["invalid"] == 1 and first["fixed"] == {"agent": 1} and first["rejected"] == 0
    assert first["errors_before"] == 2 and first["errors_after"] == 1
    assert ws.validated == ["b", "a"]  # a's broken body never reached the workspace's validation
    assert ws.staged_ever == ["b", "a"]  # ... nor was it staged: b was checked alone, and committed
    assert ws.committed == [("b", "agent"), ("a", "agent")]
    assert agent.seen == [("a", []), ("b", []), ("a", ["invalid"])]  # the second try saw why
    assert ws.checks == 3  # initial, round 1 (b alone), round 2 (a)


def test_the_workspace_may_reject_a_body_that_does_not_parse():
    ws = FakeWorkspace({"a": 1, "b": 1})
    answers = {"a": iter(["noparse", "good"]), "b": iter(["good"])}
    agent = FakeFixer("agent", lambda f: next(answers[f.key]))
    res = run(ws, [agent], patience=5)
    assert res.status == "converged" and res.rounds[0]["invalid"] == 1
    assert [(a.outcome, a.detail, a.body) for a in agent.last_history] == [
        ("invalid", "does not parse", "noparse")
    ]
    assert ws.staged_ever == ["b", "a"]


@pytest.mark.parametrize("kind", ["syntax", "syntaxfn"])
def test_a_crate_level_failure_rolls_back_and_bisects(kind):
    # b's body parses on its own (it passed validation) but breaks the crate; rustc then reports
    # nothing about a or c, which would look clean. Settled alone, only a and c may be committed.
    ws = FakeWorkspace({"a": 1, "b": 1, "c": 1})
    agent = FakeFixer("agent", lambda f: kind if f.key == "b" else "good", max_attempts=1)
    res = run(ws, [agent], patience=5)
    assert sorted(ws.committed) == [("a", "agent"), ("c", "agent")]
    assert ws.staged == {} and ws.bad == {"a": 0, "b": 1, "c": 0}
    r = res.rounds[0]
    assert r["fixed"] == {"agent": 2} and r["invalid"] == 1 and r["rejected"] == 0
    assert r["errors_before"] == 3 and r["errors_after"] == 1 and r["failing_after"] == 1
    assert res.report.failures.keys() == {"b"} and res.report.unattributed == []
    assert ws.checks <= 2 + 2 * 3  # bisecting, not re-checking everything one by one forever
    assert res.review_queue[0]["function"] == "b"


def test_an_unattributed_error_that_was_already_there_is_not_blamed_on_a_candidate():
    ws = FakeWorkspace({"a": 1, "b": 1}, unattributed=2)
    res = run(ws, [FakeFixer("agent", "good")], patience=5)
    assert sorted(ws.committed) == [("a", "agent"), ("b", "agent")] and ws.checks == 2
    assert res.rounds[0]["invalid"] == 0 and res.status == "exhausted"


@pytest.mark.parametrize("answer", ["much-better", "better"])
def test_a_candidate_that_only_lowers_the_error_count_is_not_committed(answer):
    ws = FakeWorkspace({"a": 3})
    agent = FakeFixer("agent", answer, max_attempts=2)
    res = run(ws, [agent], patience=5)
    assert ws.committed == [] and ws.bad == {"a": 3} and ws.staged == {}
    assert res.rounds[0]["rejected"] == 1 and res.rounds[0]["errors_after"] == 3
    assert res.rounds[0]["fixed"] == {}
    assert agent.seen[1] == ("a", ["still-failing"])  # fed back: it got better but is not done
    assert len(res.report.failures["a"].errors) == 3


def test_a_candidate_that_changes_nothing_is_not_better():
    ws = FakeWorkspace({"a": 2})
    agent = FakeFixer("agent", "no effect", max_attempts=2)
    run(ws, [agent], patience=5)
    assert agent.seen[1] == ("a", ["not-better"]) and ws.committed == []


@pytest.mark.parametrize("answer", ["keeps-todo", "adds-todo"])
def test_a_candidate_that_leaves_or_adds_a_todo_is_not_fixed(answer):
    # `keeps-todo`: the errors go away but a todo!() is left (2 problems -> 1); `adds-todo`: the
    # function had only an error and ends with a todo!() instead (1 -> 1): neither is a fix
    ws = FakeWorkspace({"a": 1}, todos={"a": 1 if answer == "keeps-todo" else 0})
    agent = FakeFixer("agent", answer, max_attempts=2)
    res = run(ws, [agent], patience=5)
    assert ws.committed == [] and res.rounds[0]["fixed"] == {} and res.rounds[0]["rejected"] == 1
    assert res.report.failures["a"].badness == (2 if answer == "keeps-todo" else 1)


def test_a_fix_that_breaks_another_function_is_rejected():
    ws = FakeWorkspace({"a": 1, "b": 1})
    agent = FakeFixer("agent", "good breaks b", only={"a"}, max_attempts=1)
    res = run(ws, [agent], patience=5)
    assert ws.committed == [] and ws.bad == {"a": 1, "b": 1}
    assert res.rounds[0]["fixed"] == {} and res.rounds[0]["rejected"] == 1
    assert res.report.failures["b"].badness == 1  # b is back to what it was


def test_a_breaking_candidate_does_not_take_a_valid_one_down_with_it():
    ws = FakeWorkspace({"a": 1, "b": 1, "c": 1})
    agent = FakeFixer(
        "agent",
        lambda f: "good breaks c" if f.key == "a" else "good",
        only={"a", "b"},  # nobody works on c: its new error can only come from a's candidate
        max_attempts=1,
    )
    res = run(ws, [agent], patience=5)
    assert ws.committed == [("b", "agent")] and ws.bad == {"a": 1, "b": 0, "c": 1}
    assert res.rounds[0]["fixed"] == {"agent": 1} and res.rounds[0]["rejected"] == 1
    assert res.report.failures.keys() == {"a", "c"} and res.report.total == 2
