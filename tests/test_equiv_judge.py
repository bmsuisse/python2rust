"""The equivalence judge: parsing, confirmation, budget, cache, spot check. No network."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest

from python2rust.agents import BackendError, Completion
from python2rust.equiv_judge import (
    PROMPT_VERSION,
    VERDICTS,
    Judge,
    JudgeCase,
    load_prompts,
)

# (python_output, rust_output, expected)
CALIBRATION: list[tuple[Any, Any, str]] = [
    ("a  b\n", "a b", "same"),
    ({"a": 1, "b": 2}, {"b": 2, "a": 1}, "same"),
    ({"x": [1, 2], "y": "hi   there"}, {"y": "hi there", "x": [1, 2]}, "same"),
    ("  ok ", "ok", "same"),
    (-3, 3, "different"),
    (41, 42, "different"),
    ([1, 2, 3], [1, 2, 3, 4], "different"),
    ([1, 2, 3], [1, 2], "different"),
    (1, "1", "different"),
    (1, 1.0, "different"),
    (None, 0, "different"),
    ({"a": None}, {"a": "None"}, "different"),
    (5, {"err": "ValueError"}, "different"),
    ({"err": "ValueError"}, {"err": "KeyError"}, "different"),
    (0.1234567, 0.1234568, "different"),
    ([1, 2, 3], [3, 2, 1], "different"),
    ("café", "cafÃ©", "different"),
    ({"k": [1, 2]}, {"k": [2, 1]}, "different"),
]

_extra = Path(__file__).parent / "data" / "wrong_but_compiles" / "calibration.json"
if _extra.is_file():
    CALIBRATION += [
        (p["python"], p["rust"], p["expected"])
        for p in json.loads(_extra.read_text(encoding="utf-8"))
    ]

_LINE = re.compile(r"^\[([AB])\] (Python|Rust) \w+: (.*)$", re.M)


def _compare(a: Any, b: Any) -> str:
    """same | unsure | different, as a conservative judge would see it."""
    if type(a) is not type(b):
        return "different"
    if isinstance(a, str):
        return "same" if " ".join(a.split()) == " ".join(b.split()) else "different"
    if isinstance(a, float):
        if a == b:
            return "same"
        return "unsure" if round(a, 6) == round(b, 6) else "different"
    if isinstance(a, dict):
        if a.keys() != b.keys():
            return "different"
        parts = [_compare(a[k], b[k]) for k in a]
    elif isinstance(a, list):
        if len(a) != len(b):
            return "different"
        parts = [_compare(x, y) for x, y in zip(a, b, strict=True)]
    else:
        return "same" if a == b else "different"
    return next((p for p in ("different", "unsure") if p in parts), "same")


def reply(verdict: str, reason: str = "r", confidence: Any = 0.9) -> str:
    return json.dumps({"verdict": verdict, "reason": reason, "confidence": confidence})


def conservative(kind: str, system: str, user: str) -> str:
    outs = {label: json.loads(raw) for _, label, raw in _LINE.findall(user)}
    return reply(_compare(outs["Python"], outs["Rust"]))


class FakeBackend:
    name = "fake"

    def __init__(self, answer: Callable[[str, str, str], str] | list[str] = conservative):
        self._answer = answer
        self.calls: list[tuple[str, str, str, dict[str, Any], float]] = []

    def complete(
        self,
        kind: str,
        payload: dict[str, Any],
        system: str,
        user: str,
        *,
        temperature: float = 0.0,
        max_tokens: int = 4096,
    ) -> Completion:
        self.calls.append((kind, system, user, payload, temperature))
        if isinstance(self._answer, list):
            return Completion(self._answer[len(self.calls) - 1])
        return Completion(self._answer(kind, system, user))

    @property
    def kinds(self) -> list[str]:
        return [c[0] for c in self.calls]


def mk(py: Any = "py-out", rs: Any = "rs-out", function: str = "f") -> JudgeCase:
    return JudgeCase(
        function=function,
        python_source=f"def {function}(x):\n    return x\n",
        rust_source=f"fn {function}(x: i64) -> i64 {{ x }}",
        args=[1],
        python_output=py,
        rust_output=rs,
        diff=[{"path": "$", "kind": "text", "python": py, "rust": rs}],
    )


# --- prompt file ----------------------------------------------------------------------------


def test_prompt_file_sections():
    prompts = load_prompts()
    assert set(prompts) == {"system", "user:primary", "user:confirm", "user:spot"}
    assert len({prompts[k] for k in prompts if k.startswith("user:")}) == 3
    assert "unsure" in prompts["system"] and "different" in prompts["system"]
    from importlib.resources import files

    text = files("python2rust").joinpath("prompts/judge_v1.md").read_text(encoding="utf-8")
    assert PROMPT_VERSION in text.splitlines()[0]
    assert VERDICTS == ("same", "different", "unsure")


# --- verdicts -------------------------------------------------------------------------------


@pytest.mark.parametrize(("py", "rs", "expected"), CALIBRATION)
def test_calibration_conservative_fake(py: Any, rs: Any, expected: str):
    result = Judge(FakeBackend()).judge(mk(py, rs))
    assert result.verdict == expected
    assert result.confirmed is (expected == "same")


@pytest.mark.parametrize("text", ["not json", "{}", '{"verdict": "banana"}', ""])
def test_ill_formed_is_different(text: str):
    backend = FakeBackend(lambda *_: text)
    result = Judge(backend).judge(mk())
    assert (result.verdict, result.reason, result.calls) == (
        "different",
        "ill-formed judge output",
        1,
    )
    assert backend.kinds == ["equiv-judge"]


def test_unsure_is_different():
    result = Judge(FakeBackend(lambda *_: reply("unsure"))).judge(mk())
    assert result.verdict == "different" and not result.confirmed and result.calls == 1


def test_verdict_is_case_insensitive_and_confidence_clamped():
    backend = FakeBackend([reply(" SAME ", confidence=7), reply("Same", confidence="x")])
    result = Judge(backend).judge(mk())
    assert result.verdict == "same"
    assert result.confidence == 1.0  # primary clamped from 7; the unusable "x" is ignored
    assert Judge(FakeBackend([reply("different", confidence=-2)])).judge(mk()).confidence == 0.0


def test_same_needs_confirmation_and_swaps_outputs():
    backend = FakeBackend(lambda *_: reply("same"))
    result = Judge(backend).judge(mk("py-out", "rs-out"))
    assert (result.verdict, result.confirmed, result.calls) == ("same", True, 2)
    assert backend.kinds == ["equiv-judge", "equiv-judge-confirm"]
    assert all(c[4] == 0 for c in backend.calls)
    user1, user2 = backend.calls[0][2], backend.calls[1][2]
    assert user1 != user2
    assert '[A] Python output: "py-out"' in user1 and '[B] Rust output: "rs-out"' in user1
    assert '[A] Rust returned: "rs-out"' in user2 and '[B] Python returned: "py-out"' in user2


def test_payload_is_only_the_case():
    backend = FakeBackend(lambda *_: reply("different"))
    case = mk()
    Judge(backend).judge(case)
    assert backend.calls[0][3] == asdict(case)


@pytest.mark.parametrize("second", [reply("different"), reply("unsure"), "garbage"])
def test_disagreement_is_not_same(second: str):
    backend = FakeBackend([reply("same"), second])
    result = Judge(backend).judge(mk())
    assert (result.verdict, result.confirmed, result.calls) == ("different", False, 2)
    assert "disagree" in result.reason


# --- cache ----------------------------------------------------------------------------------


def test_cache_hit_makes_no_calls(tmp_path: Path):
    backend = FakeBackend(lambda *_: reply("same"))
    cache = tmp_path / "nested" / "cache"
    first = Judge(backend, cache_dir=cache).judge(mk())
    n = len(backend.calls)
    judge = Judge(backend, cache_dir=cache)
    second = judge.judge(mk())
    assert len(backend.calls) == n
    assert (second.cached, second.calls, judge.cache_hits, judge.calls_used) == (True, 0, 1, 0)
    assert (second.verdict, second.confirmed) == (first.verdict, first.confirmed)
    assert first.cached is False


def test_cache_key_covers_model_and_profile(tmp_path: Path):
    backend = FakeBackend(lambda *_: reply("different"))
    Judge(backend, cache_dir=tmp_path, model="m1").judge(mk())
    Judge(backend, cache_dir=tmp_path, model="m1").judge(mk())
    assert len(backend.calls) == 1
    Judge(backend, cache_dir=tmp_path, model="m2").judge(mk())
    Judge(backend, cache_dir=tmp_path, model="m1", profile={"p": 1}).judge(mk())
    assert len(backend.calls) == 3


def test_unjudged_is_not_cached(tmp_path: Path):
    def boom(*_: str) -> str:
        raise BackendError("down")

    Judge(FakeBackend(boom), cache_dir=tmp_path).judge(mk())
    assert not list(tmp_path.glob("*.json"))
    ok = FakeBackend(lambda *_: reply("different"))
    assert Judge(ok, cache_dir=tmp_path).judge(mk()).cached is False
    assert len(list(tmp_path.glob("*.json"))) == 1


def test_corrupt_cache_is_ignored(tmp_path: Path):
    backend = FakeBackend(lambda *_: reply("different"))
    Judge(backend, cache_dir=tmp_path).judge(mk())
    for f in tmp_path.glob("*.json"):
        f.write_text("{not json", encoding="utf-8")
    result = Judge(backend, cache_dir=tmp_path).judge(mk())
    assert result.cached is False and len(backend.calls) == 2


# --- budget and failures ---------------------------------------------------------------------


def test_budget_one_cannot_confirm_a_same():
    backend = FakeBackend(lambda *_: reply("same"))
    judge = Judge(backend, budget=1)
    result = judge.judge(mk())
    assert result.verdict == "unjudged" and not result.confirmed
    assert (judge.calls_used, len(backend.calls), result.calls) == (1, 1, 1)
    assert judge.remaining() == 0


def test_budget_two_allows_one_same_pair_then_unjudged():
    backend = FakeBackend(lambda *_: reply("same"))
    judge = Judge(backend, budget=2)
    assert judge.judge(mk("a", "b", "f")).verdict == "same"
    second = judge.judge(mk("c", "d", "g"))
    assert (second.verdict, second.calls, second.reason) == (
        "unjudged",
        0,
        "judge budget exhausted",
    )
    assert len(backend.calls) == 2 and judge.calls_used == 2


@pytest.mark.parametrize("exc", [BackendError("rate limited"), RuntimeError("boom")])
def test_backend_failure_is_unjudged(exc: Exception):
    def boom(*_: str) -> str:
        raise exc

    result = Judge(FakeBackend(boom)).judge(mk())
    assert result.verdict == "unjudged" and str(exc) in result.reason


def test_confirm_failure_never_records_same():
    def flaky(kind: str, *_: str) -> str:
        if kind == "equiv-judge-confirm":
            raise BackendError("down")
        return reply("same")

    result = Judge(FakeBackend(flaky)).judge(mk())
    assert result.verdict == "unjudged" and result.calls == 2


# --- spot check ------------------------------------------------------------------------------


def test_spot_check_is_separate_from_budget_and_cache(tmp_path: Path):
    backend = FakeBackend(lambda *_: reply("same"))
    judge = Judge(backend, cache_dir=tmp_path, budget=2)
    judge.judge(mk())
    assert judge.calls_used == 2
    primary, confirm = backend.calls[0][2], backend.calls[1][2]
    spot = judge.spot_check(mk())
    assert spot.verdict == "same" and not spot.cached
    assert backend.calls[2][0] == "equiv-judge-spot" and backend.calls[2][4] == 0
    assert backend.calls[2][2] not in (primary, confirm)
    assert '[A] Python gave: "py-out"' in backend.calls[2][2]
    assert (judge.calls_used, judge.spot_calls, judge.remaining()) == (2, 1, 0)
    judge.spot_check(mk())  # not cached, and not stopped by an exhausted budget
    assert judge.spot_calls == 2 and len(backend.calls) == 4


def test_spot_check_different_and_failure():
    assert Judge(FakeBackend(lambda *_: reply("unsure"))).spot_check(mk()).verdict == "different"

    def boom(*_: str) -> str:
        raise BackendError("down")

    assert Judge(FakeBackend(boom)).spot_check(mk()).verdict == "unjudged"
