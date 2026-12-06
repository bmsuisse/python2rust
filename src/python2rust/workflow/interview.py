"""The interview behind `python2rust init`: the questions, answer validation, and the project TOML.

The agent asks the human; this module only describes the questions (`questions_doc`), checks the
answers (`resolve`) and turns them into `python2rust.toml` (`render_toml`). Nothing here is interactive.
"""

from __future__ import annotations

import json
import re
from typing import Any

from python2rust.agent.agents import BACKENDS
from python2rust.errors import UsageError

Option = tuple[str, str, str]  # (value, label, consequence)

_REVIEW_AREAS: dict[str, tuple[str, list[str]]] = {
    "auth": ("authentication and authorisation", [r"\b(jwt|oauth|bcrypt|passlib|login|password|api_key)\b"]),
    "crypto": ("cryptography and secrets", [r"\b(hashlib|hmac|secrets|cryptography|ssl)\b"]),
    "sql-writes": ("SQL that writes", [r"\b(INSERT|UPDATE|DELETE|DROP)\b.*\b(INTO|SET|FROM|TABLE)\b"]),
    "network": ("network calls", [r"\b(socket|requests|httpx|urllib|aiohttp|smtplib)\b"]),
    "subprocess": ("subprocesses and shell", [r"\b(subprocess|os\.system|os\.popen)\b"]),
    "file-writes": ("file writes and deletes", [r"\.(write_text|write_bytes|unlink|rmtree)\(", r"\bopen\([^)]*['\"][wax]"]),
}  # fmt: skip
REVIEW_AREAS = tuple(_REVIEW_AREAS)

_YES_NO: list[Option] = [
    ("yes", "yes", "allowed"),
    ("no", "no", "not allowed"),
]


def _q(
    id: str, question: str, why: str, options: list[Option], default: Any, ask_human: bool,
    *, kind: str = "choice", only_if: dict[str, list[str]] | None = None, pattern: str | None = None,
) -> dict[str, Any]:  # fmt: skip
    return {
        "id": id,
        "question": question,
        "why_it_matters": why,
        "kind": kind,
        "options": [{"value": v, "label": lab, "consequence": c} for v, lab, c in options],
        "default": default,
        "ask_human": ask_human,
        "only_if": only_if,
        "pattern": pattern,
    }


_ON_BACKEND = {"backend": ["cmd", "anthropic", "openai", "azure"]}

QUESTIONS: list[dict[str, Any]] = [
    _q("goal", "What is the goal of this port?",
       "It decides how much of the code is ported and how strict the checks are.",
       [("full-port", "retire the Python: port everything in scope", "every unit is ported and verified; Python is deleted last"),
        ("hot-path", "hot paths or a library: port a few modules, keep the rest", "only the units you scope are ported; the rest stays Python behind a bridge"),
        ("service", "rewrite a service", "ports behaviour at the service boundary; HTTP and async choices matter most"),
        ("prototype", "learn or prototype", "fast and approximate; stops at drafts, nothing is claimed verified")],
       "full-port", True),
    _q("scope", "Which paths or modules should be ported?",
       "Only these are planned. Everything else is left alone.",
       [(".", "the whole project", "all modules found below the project root"),
        ("src", "the src directory", "only modules below src/")],
       ["."], True, kind="list"),
    _q("keep_python", "Which paths or modules must stay Python?",
       "Units that import them need a bridge or a port of the same API; the plan flags them.",
       [("", "nothing", "everything in scope is ported")],
       [], False, kind="list"),
    _q("equivalence", "How equal must the Rust output be to the Python output?",
       "It sets the comparison used by `verify --level equiv`.",
       [("strict", "strict: byte for byte", "no normalisation; ordering, float text and error text must match"),
        ("functional", "functional: same meaning", "canonical JSON, float tolerance and the [equivalence] rules in python2rust.toml"),
        ("functional-judge", "functional, plus an AI judge for the leftovers", "outputs the rules cannot settle go to a model; needs a backend; judged passes are queued for review")],
       "functional", True),
    _q("float_tolerance", "How close must two floats be to count as equal?",
       "Floats are compared exactly unless you choose a relative tolerance; a tolerance can hide a real "
       "rounding difference, so pick one only for a reason.",
       [("exact", "exact: identical floats only", "no tolerance; the default"),
        ("1e-9", "relative 1e-9", "tiny rounding differences count as equal"),
        ("1e-6", "relative 1e-6", "looser; summation order may differ")],
       "exact", False, kind="text", only_if={"equivalence": ["functional", "functional-judge"]},
       pattern=r"exact|\d+(\.\d+)?([eE][-+]?\d+)?"),
    _q("oracles", "Where do trusted examples of correct behaviour come from?",
       "Equivalence is only as good as its inputs. Passing ported tests alone proves little.",
       [("existing-tests", "the project's tests", "asserts in test files seed the cases"),
        ("doctests", "doctests", "docstring examples seed the cases"),
        ("generated-cases", "generated inputs", "edge and random values from the type annotations"),
        ("recorded-captures", "recorded real inputs", "you provide captures; replay them through both sides"),
        ("openapi-contract", "an OpenAPI contract", "diffed against the Rust service with `python2rust contract`")],
       ["existing-tests", "doctests", "generated-cases"], True, kind="multi"),
    _q("run_python", "May python2rust run your Python code to compare outputs?",
       "Equivalence testing executes your modules (top-level code included) in a child process with best-effort limits. "
       "Even with `yes`, nothing runs unless the command itself carries `--run-python`.",
       [("yes", "yes, I trust this code", "the briefs show `done UNIT --run-python`; only a run with that flag executes your code"),
        ("no", "no, never run it", "nothing is executed; `done` records the unit at the tier that ran and says equivalence was not verified")],
       "no", True),
    _q("backend", "May code be sent to a model, and which one?",
       "Nothing leaves this machine unless you choose a backend. It receives function source and compiler output.",
       [("none", "no model: dry run", "tasks are printed for the calling agent; nothing is sent"),
        ("cmd", "a command you run (for example `claude -p`)", "task JSON goes to that command"),
        ("anthropic", "Anthropic API", "function source and errors are sent to Anthropic"),
        ("openai", "OpenAI-compatible API", "function source and errors are sent to that endpoint"),
        ("azure", "Azure OpenAI deployment", "function source and errors are sent to that deployment")],
       "none", True),
    _q("agent_cmd", "Which command is the model backend?",
       "It is run on this machine with the task JSON on stdin.",
       [("claude -p", "claude -p", "uses the local Claude CLI")],
       "claude -p", True, kind="text", only_if={"backend": ["cmd"]}),
    _q("model", "Which model name?", "Empty means the backend's default.",
       [("", "backend default", "no model name is passed")],
       "", False, kind="text", only_if={"backend": ["anthropic", "openai", "azure"]}),
    _q("budget_tokens", "Token budget for model calls (0 = no cap)?",
       "The repair loop stops when it is spent.",
       [("500000", "500000", "a few modules"), ("0", "no cap", "can get expensive")],
       500000, True, kind="int", only_if=_ON_BACKEND),
    _q("budget_seconds", "Time budget in seconds for the repair loop (0 = no cap)?",
       "Bounds wall-clock time per `port` run.",
       [("3600", "3600", "one hour"), ("0", "no cap", "runs until done or out of tokens")],
       3600, True, kind="int", only_if=_ON_BACKEND),
    _q("crate_name", "What is the Rust crate called?",
       "Used for Cargo.toml and the output directory rust/<name>.",
       [("ported", "ported", "generic placeholder")],
       "ported", False, kind="text", pattern=r"^[a-z][a-z0-9_-]*$"),
    _q("crate_layout", "How should the crates be laid out?",
       "Decides where lib.rs and main.rs go.",
       [("lib", "one library crate", "everything below one lib.rs"),
        ("lib-bin", "library plus a binary", "adds a thin main.rs"),
        ("workspace", "a workspace of crates", "one crate per top-level package"),
        ("axum-workspace", "layered Axum + Utoipa workspace", "core lib + api bin with routes/handlers/services/models and layering ratchet")],
       "lib", False),
    _q("lint_profile", "Which BeautifulRust lint & review profile?",
       "Sets the clippy/rustc baseline and `python2rust review` rules.",
       [("application", "application / service (recommended for FastAPI ports)", "forbids unsafe, requires #[expect(..., reason)], allows utoipa elided lifetimes, skips library-only doc lints"),
        ("library", "published library (strict BeautifulRust)", "adds pedantic, missing_docs, exhaustive_enums, unwrap_used, and max-fn-params-bools = 0"),
        ("none", "vanilla clippy defaults", "no extra lint profile")],
       "application", False),
    _q("error_style", "How should Python exceptions become Rust errors?",
       "It shapes every fallible signature.",
       [("crate-enum", "one error enum for the crate", "simple signatures; one place to add variants"),
        ("per-module", "one error type per module", "tight types; more conversions")],
       "crate-enum", False),
    _q("int_overflow", "What happens when integer arithmetic overflows?",
       "Python ints never overflow; Rust ints do. Equivalence reports the difference.",
       [("checked", "checked: overflow is an error", "closest to Python for failures, small cost"),
        ("wrapping", "wrapping: wrap around", "fast; silently differs from Python"),
        ("native", "native: plain operators", "panics in debug, wraps in release")],
       "checked", False),
    _q("ordering", "How should dicts and sets be ordered?",
       "Python dicts keep insertion order. Output order matters for strict equivalence.",
       [("insertion", "insertion-ordered maps and sets (IndexMap, IndexSet)", "matches Python dicts; one extra crate"),
        ("maps-ordered", "ordered maps, unordered sets", "IndexMap plus HashSet; set output order is not stable"),
        ("hash", "std HashMap and HashSet", "fastest; iteration order differs from Python")],
       "insertion", False),
    _q("async_http", "Which async and HTTP stack?",
       "Only matters for code with async functions or HTTP.",
       [("tokio-axum-reqwest", "tokio + axum + reqwest", "the common async stack"),
        ("sync", "synchronous, no runtime", "async functions become blocking calls"),
        ("todo", "leave it as TODO", "async and HTTP code stays a todo!() for a human")],
       "tokio-axum-reqwest", False),
    _q("review_areas", "Which areas must a human review before they count as done?",
       "Flagged todos are never closed by an agent alone.",
       [(a, label, "needs_review, queued for a human") for a, (label, _) in _REVIEW_AREAS.items()],
       list(REVIEW_AREAS), True, kind="multi"),
    _q("commit_policy", "When should the agent commit?",
       "Controls how reviewable the history is.",
       [("unit", "one commit per unit", "easy to review and revert"),
        ("file", "one commit per file", "finer history, more commits"),
        ("none", "never commit", "you commit yourself")],
       "unit", False),
    _q("output_tier", "How far must each unit be finished?",
       "It decides which ladder rungs `done` requires.",
       [("draft", "draft: compiles", "cargo check, no todo!() left"),
        ("verified", "verified: compiles and gives the same output", "adds the equivalence rung when you allowed running Python and `done` gets --run-python"),
        ("production", "production: verified, clippy clean, tests pass", "adds clippy and cargo test")],
       "verified", True),
]  # fmt: skip

BY_ID = {q["id"]: q for q in QUESTIONS}
_SPLIT = re.compile(r"\s*,\s*")


def questions_doc() -> dict[str, Any]:
    from python2rust.cli.ops import envelope

    return envelope(
        "init",
        mode="questions",
        ok=True,
        instructions=(
            "Ask the human every question in ONE message: show each question, its options with "
            "their consequences, and the default. Questions with ask_human=true must be answered "
            "by the human; never answer them yourself. For the others, show the default and let "
            "the human override it. Then run `python2rust init --answers FILE.json` "
            "(or repeated `--answer id=value`). Skip questions whose only_if does not hold."
        ),
        questions=QUESTIONS,
    )


# --- validation ---------------------------------------------------------------------------------


def _fail(qid: str, value: Any, expected: str) -> UsageError:
    return UsageError(f"invalid answer for {qid!r}: {value!r}; {expected}")


def _as_list(qid: str, value: Any) -> list[str]:
    if isinstance(value, str):
        value = [v for v in _SPLIT.split(value.strip()) if v] if value.strip() else []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise _fail(qid, value, "expected a list of strings (or a comma-separated string)")
    return value


def check_answer(q: dict[str, Any], value: Any) -> Any:
    """The normalised answer, or a UsageError naming the question id and the allowed values."""
    qid, kind = q["id"], q["kind"]
    allowed = [o["value"] for o in q["options"]]
    if kind == "choice":
        if not isinstance(value, str) or value not in allowed:
            raise _fail(qid, value, f"allowed values: {', '.join(allowed)}")
        return value
    if kind == "multi":
        items = _as_list(qid, value)
        bad = [v for v in items if v not in allowed]
        if bad:
            raise _fail(qid, bad[0], f"allowed values: {', '.join(allowed)} (a list of these)")
        return sorted(set(items), key=allowed.index)
    if kind == "list":
        return _as_list(qid, value)
    if kind == "int":
        if isinstance(value, str) and value.strip().isdigit():
            value = int(value)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise _fail(qid, value, "expected a non-negative integer")
        return value
    if not isinstance(value, str) or (q["default"] and not value.strip()):
        raise _fail(qid, value, "expected a non-empty string")
    if q["pattern"] and not re.fullmatch(q["pattern"], value):
        raise _fail(qid, value, f"must match {q['pattern']}")
    if qid == "float_tolerance" and value.strip() != "exact" and not 0 <= float(value) < 1:
        raise _fail(qid, value, "a tolerance must be 0 <= x < 1 (or `exact`)")
    return value.strip()


def applies(q: dict[str, Any], values: dict[str, Any]) -> bool:
    cond = q["only_if"]
    return not cond or all(values.get(k) in allowed for k, allowed in cond.items())


def parse_pairs(pairs: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        if not sep or not key:
            raise UsageError(f"--answer expects id=value, got {pair!r}")
        out[key.strip()] = value
    return out


def resolve(given: dict[str, Any], *, defaults: bool) -> tuple[dict[str, Any], dict[str, str]]:
    """Validate `given` against the questions; returns (answers, source per id).

    A source is `answer`, `default` (taken) or `skipped` (the question's only_if did not hold).
    A missing ask_human answer is an error unless `defaults` is set.
    """
    unknown = sorted(set(given) - set(BY_ID))
    if unknown:
        raise UsageError(
            f"unknown question id {unknown[0]!r}; known ids: {', '.join(q['id'] for q in QUESTIONS)}"
        )
    values: dict[str, Any] = {}
    sources: dict[str, str] = {}
    missing: list[str] = []
    for q in QUESTIONS:
        qid = q["id"]
        if qid in given:
            values[qid], sources[qid] = check_answer(q, given[qid]), "answer"
        elif not applies(q, values):
            values[qid], sources[qid] = q["default"], "skipped"
        else:
            values[qid], sources[qid] = q["default"], "default"
            if q["ask_human"] and not defaults:
                missing.append(qid)
    if missing:
        raise UsageError(
            f"unanswered question(s) that need a human decision: {', '.join(missing)}. Ask the human "
            "(`python2rust init --questions --json`), or pass --defaults if they said to use the defaults"
        )
    if values["equivalence"] == "functional-judge" and values["backend"] == "none":
        raise UsageError(
            "invalid answers: equivalence 'functional-judge' needs a model backend, but backend is 'none'"
        )
    return values, sources


def warnings_for(values: dict[str, Any]) -> list[str]:
    out = []
    if values["output_tier"] != "draft" and values["run_python"] == "no":
        out.append(
            f"output_tier {values['output_tier']!r} normally includes the equivalence rung, but "
            "run_python is 'no': `done` will record that equivalence was NOT verified"
        )
    if values["goal"] == "prototype" and values["output_tier"] != "draft":
        out.append(
            "goal 'prototype' with a stricter output_tier than 'draft': check this is intended"
        )
    return out


# --- python2rust.toml ---------------------------------------------------------------------------


def _toml(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "[" + ", ".join(_toml(v) for v in value) + "]"
    return json.dumps(value)  # strings and numbers: JSON escapes are valid TOML


def review_patterns(areas: list[str]) -> list[str]:
    return [p for a in areas for p in _REVIEW_AREAS[a][1]]


def render_toml(v: dict[str, Any]) -> str:
    strict = v["equivalence"] == "strict"
    rel = 0.0 if strict or v["float_tolerance"] == "exact" else float(v["float_tolerance"])
    tol = f"{{ rel = {rel!r}, abs = 0.0 }}"
    lines = [
        "# python2rust project config, written by `python2rust init`; pass it with --config.",
        "# Core options first, then tables owned by the CLI ([patch_gate], [equivalence], [agent]).",
        "format = true",
        "vendor_runtime = false",
        f"int_overflow = {_toml(v['int_overflow'])}",
        f"set_type = {_toml('hashset' if v['ordering'] == 'hash' else 'indexset')}",
        "review_patterns = [",
        *(f"    {_toml(p)}," for p in review_patterns(v["review_areas"])),
        "]",
        "",
        "[patch_gate]",
        "allow = []  # anti-cheat rules a human chose to relax; empty = full gate",
        "",
        "[equivalence]",
        f"error_text_ignore = {_toml(not strict)}",
        "# A difference caused by a Python int beyond i64 fails the function (the default). Only a",
        '# human relaxes it: bigint = "report" lists such inputs instead of failing.',
        'bigint = "fail"',
        f"float_tolerance = {tol}",
        "",
        "[agent]",
        f"backend = {_toml(v['backend'])}",
        f"model = {_toml(v['model'])}",
        f"cmd = {_toml(v['agent_cmd'] if v['backend'] == 'cmd' else '')}",
        f"budget_tokens = {_toml(v['budget_tokens'])}",
        f"budget_seconds = {_toml(v['budget_seconds'])}",
        f"judge = {_toml(v['equivalence'] == 'functional-judge')}",
        "",
        "[lints]",
        f"profile = {_toml(v['lint_profile'])}",
        "",
    ]
    return "\n".join(lines)


def agent_flags(v: dict[str, Any]) -> list[str]:
    """CLI flags selecting the chosen backend (empty for `none`: a dry run that sends nothing)."""
    if v["backend"] not in BACKENDS or v["backend"] == "none":
        return []
    flags = ["--agent", v["backend"]]
    if v["backend"] == "cmd":
        flags += ["--agent-cmd", v["agent_cmd"]]
    elif v["model"]:
        flags += ["--model", v["model"]]
    return flags
