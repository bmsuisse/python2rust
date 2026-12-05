"""LLM judge for equivalence pairs the deterministic rules could not settle (prompt: judge_v2).

The judge only sees one function's source (and optionally the Rust source, comments removed) plus
the case values (arguments, both outputs, the rule-level diff). Everything it sees is untrusted
text (the Rust is written by an agent, the outputs by the code under test): code fences are
neutralised and every field sits between markers carrying a random per-call token the content
cannot know. It never reads files or the environment. Every call
is temperature 0. Because a wrong `same` is the costly error, a primary `same` must be confirmed by
a second, independently phrased call with the outputs swapped; anything else (`different`,
`unsure`, ill-formed output, disagreement) is `different`. `unjudged` is not a verdict about the
pair: the budget ran out or the backend failed.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import asdict, dataclass, replace
from importlib.resources import files
from pathlib import Path
from typing import Any

from python2rust.agent.agents import Backend, extract_json_object
from python2rust.agent.rustlex import LexError, lex

PROMPT_VERSION = "judge_v2"
VERDICTS = ("same", "different", "unsure")

_SECTION = re.compile(r"^<!-- (system|user:primary|user:confirm|user:spot) -->[ \t]*$", re.M)
_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")


@dataclass
class JudgeCase:
    function: str
    python_source: str
    rust_source: str | None
    args: list[Any]
    python_output: Any
    rust_output: Any
    diff: list[dict[str, Any]]


@dataclass
class JudgeResult:
    verdict: str  # same | different | unjudged
    reason: str
    confidence: float | None
    calls: int
    cached: bool
    confirmed: bool


class _Unjudged(Exception):
    """The budget ran out or the backend failed: no verdict about the pair."""


def load_prompts() -> dict[str, str]:
    """The system prompt and user templates from prompts/judge_v2.md, keyed by section name."""
    text = (
        files("python2rust")
        .joinpath(f"agent/prompts/{PROMPT_VERSION}.md")
        .read_text(encoding="utf-8")
    )
    parts = _SECTION.split(text)  # [preamble, name, body, name, body, ...]
    return {name: body.strip("\n") for name, body in zip(parts[1::2], parts[2::2], strict=True)}


NO_RUST = "(not provided)"
UNLEXABLE_RUST = "(Rust source withheld: its comments could not be removed safely)"
_FENCE = re.compile(r"`{3,}|~{3,}")


def strip_rust_comments(source: str) -> str | None:
    """`source` without line, doc and (nested) block comments; None when it cannot be tokenised.

    Uses the strict Rust lexer, so a `//` inside a string, char or raw string literal survives and
    a comment-like text can never hide from the stripper. Everything but the comments is kept
    verbatim. Doc comments (`///`, `//!`, `/** */`) carry prose the code under test does not run,
    and are the obvious place to address the judge.
    """
    try:
        tokens = lex(source, strict=True)
    except LexError:
        return None
    out, pos = [], 0
    for t in tokens:
        if t.kind != "comment":
            continue
        out.append(source[pos : t.start])
        out.append("\n" if "\n" in source[t.start : t.end] else " ")
        pos = t.end
    out.append(source[pos:])
    return re.sub(r"[ \t]+\n", "\n", "".join(out))


def _defang(text: str) -> str:
    """Untrusted text may not open or close a code fence in the prompt."""
    return _FENCE.sub("'" * 3, text)


def clean_case(case: JudgeCase) -> JudgeCase:
    """The case as a judge (and a backend's payload) may see it: no Rust comments."""
    if case.rust_source is None:
        return case
    stripped = strip_rust_comments(case.rust_source)
    return replace(case, rust_source=UNLEXABLE_RUST if stripped is None else stripped)


def _dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def _render(template: str, values: dict[str, str]) -> str:
    # One pass, so a placeholder-looking string inside the case data is never substituted.
    return _PLACEHOLDER.sub(lambda m: values.get(m[1], m[0]), template)


def _parse(text: str) -> tuple[str, str, float | None]:
    """(verdict, reason, confidence); `unsure` and anything ill-formed collapse to `different`."""
    obj = extract_json_object(text)
    raw = obj.get("verdict") if obj else None
    verdict = raw.strip().lower() if isinstance(raw, str) else ""
    if verdict not in VERDICTS:
        return "different", "ill-formed judge output", None
    reason = obj.get("reason") if obj else None
    reason = reason if isinstance(reason, str) and reason else verdict
    conf = obj.get("confidence") if obj else None
    confidence = (
        min(1.0, max(0.0, float(conf)))
        if isinstance(conf, int | float) and not isinstance(conf, bool) and conf == conf
        else None
    )
    return ("different" if verdict == "unsure" else verdict), reason, confidence


def _token(texts: Any) -> str:
    """A fresh random marker token that occurs in none of the (untrusted) texts."""
    texts = list(texts)
    while True:
        token = secrets.token_hex(8)
        if not any(token in t for t in texts):
            return token


class Judge:
    def __init__(
        self,
        backend: Backend,
        *,
        profile: dict[str, Any] | None = None,
        cache_dir: Path | None = None,
        budget: int = 20,
        model: str = "",
    ):
        self.backend, self.profile, self.cache_dir = backend, profile, cache_dir
        self.budget, self.model = budget, model
        self.calls_used = self.cache_hits = self.spot_calls = 0
        self._prompts = load_prompts()

    def remaining(self) -> int:
        return max(0, self.budget - self.calls_used)

    def judge(self, case: JudgeCase) -> JudgeResult:
        case = clean_case(case)
        key = self._cache_key(case)
        if (hit := self._cache_get(key)) is not None:
            self.cache_hits += 1
            return JudgeResult(**hit, calls=0, cached=True)
        start = self.calls_used
        try:
            verdict, reason, conf = self._ask(case, "primary", "equiv-judge")
            if verdict == "same":
                v2, r2, c2 = self._ask(case, "confirm", "equiv-judge-confirm")
                calls = self.calls_used - start
                if v2 != "same":
                    result = JudgeResult(
                        "different",
                        f"judge disagreement (primary same, confirmation {v2}): {r2}",
                        c2,
                        calls,
                        False,
                        False,
                    )
                else:
                    confs = [c for c in (conf, c2) if c is not None]
                    result = JudgeResult(
                        "same", reason, min(confs, default=None), calls, False, True
                    )
            else:
                result = JudgeResult("different", reason, conf, 1, False, False)
        except _Unjudged as exc:
            return JudgeResult("unjudged", str(exc), None, self.calls_used - start, False, False)
        self._cache_put(key, result)
        return result

    def spot_check(self, case: JudgeCase) -> JudgeResult:
        case = clean_case(case)
        try:
            verdict, reason, conf = self._ask(case, "spot", "equiv-judge-spot")
        except _Unjudged as exc:
            return JudgeResult("unjudged", str(exc), None, 0, False, False)
        return JudgeResult(verdict, reason, conf, 1, False, False)

    # -- internals ---------------------------------------------------------------------------

    def _ask(self, case: JudgeCase, role: str, kind: str) -> tuple[str, str, float | None]:
        spot = role == "spot"
        if not spot and self.calls_used >= self.budget:
            raise _Unjudged("judge budget exhausted")
        swapped = role == "confirm"
        label_a, label_b = ("Rust", "Python") if swapped else ("Python", "Rust")
        out_a, out_b = (case.python_output, case.rust_output)
        if swapped:
            out_a, out_b = out_b, out_a
        raw = {
            "python_source": case.python_source,
            "rust_source": case.rust_source or NO_RUST,
            "args": json.dumps(case.args, ensure_ascii=False, default=str),
            "output_a": json.dumps(out_a, ensure_ascii=False, default=str),
            "output_b": json.dumps(out_b, ensure_ascii=False, default=str),
            "diff": json.dumps(case.diff, ensure_ascii=False, default=str),
        }
        token = _token(raw.values())
        values = {
            name: (
                f"<<<{token}:{name}>>>\n{_defang(text)}\n<<<END {token}:{name}>>>"
                if name.endswith("source")
                else f"<<<{token}:{name}>>> {_defang(text)} <<<END {token}:{name}>>>"
            )
            for name, text in raw.items()
        }
        user = _render(
            self._prompts[f"user:{role}"],
            {
                **values,
                "token": token,
                "function": case.function,
                "label_a": label_a,
                "label_b": label_b,
            },
        )
        if spot:
            self.spot_calls += 1
        else:
            self.calls_used += 1
        try:
            completion = self.backend.complete(
                kind,
                asdict(case),
                self._prompts["system"],
                user,
                temperature=0.0,
                max_tokens=512,
            )
        except Exception as exc:
            raise _Unjudged(f"judge backend failed: {exc}") from exc
        return _parse(completion.text)

    def _cache_key(self, case: JudgeCase) -> str:
        name = getattr(self.backend, "name", type(self.backend).__name__)
        parts = [
            case.function,
            hashlib.sha256(case.python_source.encode()).hexdigest(),
            _dump(case.python_output),
            _dump(case.rust_output),
            self.profile,
            PROMPT_VERSION,
            name,
            self.model,
        ]
        return hashlib.sha256(_dump(parts).encode()).hexdigest()

    def _cache_get(self, key: str) -> dict[str, Any] | None:
        if self.cache_dir is None:
            return None
        try:
            data = json.loads((self.cache_dir / f"{key}.json").read_text(encoding="utf-8"))
            if data["verdict"] in ("same", "different") and isinstance(data["reason"], str):
                return {
                    "verdict": data["verdict"],
                    "reason": data["reason"],
                    "confidence": data.get("confidence"),
                    "confirmed": bool(data.get("confirmed")),
                }
        except OSError, ValueError, KeyError, TypeError:
            pass
        return None

    def _cache_put(self, key: str, result: JudgeResult) -> None:
        if self.cache_dir is None:
            return
        entry = {
            "verdict": result.verdict,
            "reason": result.reason,
            "confidence": result.confidence,
            "confirmed": result.confirmed,
        }
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            (self.cache_dir / f"{key}.json").write_text(_dump(entry), encoding="utf-8")
        except OSError:
            pass
