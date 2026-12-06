"""Fixers for the repair loop, cheapest first.

* `AutofixFixer` (free, local): applies the compiler's own suggested edits that lie inside the failing
  function (rustfix-style: byte spans and replacements from the JSON diagnostics), plus a small rule
  set for the common shapes: a missing import (`use` is moved into the function body), `.clone()` for a
  moved value (E0382), the conversion rustc suggests for mismatched types (E0308). Every candidate is
  re-verified by the loop, so a wrong guess is rolled back.
* `AgentFixer` (paid, leaves the machine): one model call with a minimal prompt (the Python function,
  the failing Rust function, the compiler errors with Python lines, signatures of the items it uses);
  the answer is the replacement function body only.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from python2rust.agent import agents
from python2rust.agent.loop import Attempt, Candidate, Failure

# rustc codes whose suggestions are applied even when rustc marks them "maybe incorrect"
RULE_CODES = frozenset(
    {"E0382", "E0308", "E0412", "E0425", "E0433", "E0432", "E0405", "E0423", "E0599"}
)

SYSTEM_PROMPT = """\
You repair one Rust function that was machine-translated from Python. Your answer replaces the function BODY only.
Rules:
- Preserve the Python behaviour exactly: same results, same error cases, same defaults, same order of checks.
- Output the code that goes BETWEEN the function's outer braces. Do not repeat the signature, do not add commentary.
- Do not use todo!, unimplemented!, panic!, unwrap(), expect(), #[allow], unsafe, or Default::default() as a stand-in value: handle the case or propagate the error.
- Write idiomatic Rust (BeautifulRust principles): prefer `?` and typed errors, avoid unnecessary clones, use `TryFrom` over lossy `as` casts, never hold a sync Mutex/RwLock guard across `.await`, and never block Tokio worker threads with `std::fs` or `std::thread::sleep`.
- For FastAPI/Axum route code: authenticate/authorize before validating query/body (401/403 before 422), keep one `routes!()` call per distinct path, and return `ApiError` or `Box<Response>` rather than a bare `Response`.
- Use only the standard library and the crates already used in the signatures shown (serde, serde_json, indexmap, chrono, uuid).
- Put any `use` declarations at the top of your answer; they are valid inside a function body.
Reply with exactly one ```rust fenced block containing the body, or a JSON object {"replacement": "<body>"}.\
"""


def apply_edits(f: Failure, allowed: Callable[[dict[str, Any], str | None], bool]) -> str | None:
    """The function body after applying the usable suggested edits, or None if there are none."""
    data = f.file_text.encode()
    start, end = f.body_span
    edits: list[tuple[int, int, str]] = []
    imports: list[str] = []
    for err in f.errors:
        for s in err.suggestions:
            if not allowed(s, err.code):
                continue
            b0, b1, new = s["byte_start"], s["byte_end"], s["replacement"]
            if start <= b0 and b1 <= end:
                edits.append((b0, b1, new))
            elif b0 == b1 and new.lstrip().startswith("use "):
                imports.append(new.strip())  # an import elsewhere: a use inside the body works too
    if not edits and not imports:
        return None
    body = data[start:end]
    last = len(body) + 1
    for b0, b1, new in sorted(set(edits), reverse=True):
        if b1 - start > last:  # overlaps a later edit: skip
            continue
        body = body[: b0 - start] + new.encode() + body[b1 - start :]
        last = b0 - start
    text = body.decode(errors="replace")
    for imp in sorted(set(imports)):
        if imp not in text:
            text = f"\n{imp}{text}"
    return text


def _allowed(s: dict[str, Any], code: str | None) -> bool:
    return s.get("applicability") == "MachineApplicable" or code in RULE_CODES


class AutofixFixer:
    name = "autofix"
    paid = False
    max_attempts: int | None = 1
    est_tokens = 0

    def applicable(self, f: Failure) -> bool:
        return any(_allowed(s, e.code) for e in f.errors for s in e.suggestions)

    def propose(self, f: Failure, history: Sequence[Attempt]) -> Candidate | None:
        body = apply_edits(f, _allowed)
        if body is None or body.strip() == f.body.strip():
            return None
        return Candidate(body, 0, "compiler suggestions")

    def task(self, f: Failure, history: Sequence[Attempt]) -> dict[str, Any]:
        return {"fixer": self.name, "function": f.key}


# --- agents -------------------------------------------------------------------------------------


def signatures_for(f: Failure, rust_files: Mapping[str, str], limit: int = 8) -> list[str]:
    """Signatures of items the failing function mentions (fn headers, struct/enum definitions)."""
    words = set(re.findall(r"[A-Za-z_]\w*", f.rust + " ".join(e.message for e in f.errors)))
    words.discard(f.function.split(".")[-1])
    found: list[str] = []
    pattern = re.compile(
        r"^[ \t]*(?:pub(?:\([^)]*\))?\s+)?(?:(?:async|const|unsafe)\s+)*(fn|struct|enum|type|trait)\s+(\w+)",
        re.M,
    )
    for text in rust_files.values():
        for m in pattern.finditer(text):
            if m.group(2) not in words or len(found) >= limit:
                continue
            tail = text[m.start() :]
            if m.group(1) == "fn":
                head = tail.split("{", 1)[0].split(";", 1)[0]
            elif m.group(1) in ("struct", "enum", "trait"):
                head = (
                    tail[: tail.find("}") + 1]
                    if "{" in tail.split(";", 1)[0]
                    else tail.split(";", 1)[0] + ";"
                )
            else:
                head = tail.split(";", 1)[0] + ";"
            found.append("\n".join(head.strip().splitlines()[:25]))
    return found


def build_task(
    f: Failure,
    history: Sequence[Attempt],
    tier: str,
    signatures: Sequence[str],
    rules: Sequence[str] = (),
) -> dict[str, Any]:
    """The request for one function (also the JSON a `cmd` agent receives under `task`)."""
    attempt = len(history) + 1
    task: dict[str, Any] = {
        "schema_version": 1,
        "kind": "function-body",
        "task_id": f"{f.key}#{attempt}",
        "tier": tier,
        "file": f.file,
        "function": f.function,
        "python": {"file": f.file, "line": f.python_line, "snippet": f.python},
        "rust": {"line": f.rust_line, "function": f.rust},
        "errors": [
            {
                "code": e.code,
                "message": e.message,
                "rust_line": e.rust_line,
                "python_line": e.python_line,
            }
            for e in f.errors[:12]
        ],
        "open_todos": f.todos,
        "signatures": list(signatures),
        "previous_attempts": [
            {
                "outcome": a.outcome,
                "detail": a.detail,
                "replacement": a.body,
                "errors": [e.message for e in a.errors[:6]],
            }
            for a in history[-2:]
        ],
        "instruction": "Return the replacement function body only; see `system` for the rules.",
    }
    if rules:
        task["project_rules"] = list(rules)
    return task


def render_user_prompt(task: Mapping[str, Any]) -> str:
    """The user message sent to a model: minimal context, nothing else from the project."""
    out = [
        f"Python function ({task['python']['file']}:{task['python']['line']}):",
        "```python",
        task["python"]["snippet"],
        "```",
        "",
        "Current Rust function (it must be replaced; its signature stays):",
        "```rust",
        task["rust"]["function"],
        "```",
    ]
    if task["errors"]:
        out += ["", "Compiler errors (with the Python line they map to):"]
        out += [
            f"- {e['code'] or 'error'}: {e['message']} (Rust line {e['rust_line']}, Python line {e['python_line']})"
            for e in task["errors"]
        ]
    if task["open_todos"]:
        out += [
            "",
            f"The function still contains {task['open_todos']} todo!() placeholder(s): implement them.",
        ]
    if task["signatures"]:
        out += ["", "Signatures of items it uses:", "```rust", *task["signatures"], "```"]
    if task.get("project_rules"):
        out += ["", "Project rules (always follow):", *task["project_rules"]]
    for a in task["previous_attempts"]:
        out += [
            "",
            f"A previous attempt was rejected ({a['outcome']}: {a['detail']}). It was:",
            "```rust",
            a["replacement"],
            "```",
        ]
        if a["errors"]:
            out += ["It produced: " + "; ".join(a["errors"])]
    out += ["", "Reply with the new function body only."]
    return "\n".join(out)


class AgentFixer:
    paid = True

    def __init__(
        self,
        backend: agents.Backend,
        name: str = "agent",
        *,
        max_attempts: int | None = None,
        est_tokens: int = 4000,
        signatures: Callable[[Failure], list[str]] | None = None,
        rules: Callable[[Failure], list[str]] | None = None,
    ):
        self.backend, self.name = backend, name
        self.max_attempts, self.est_tokens = max_attempts, est_tokens
        self._signatures = signatures or (lambda f: [])
        self._rules = rules or (lambda f: [])

    def applicable(self, f: Failure) -> bool:
        return True

    def task(self, f: Failure, history: Sequence[Attempt]) -> dict[str, Any]:
        t = build_task(f, history, self.name, self._signatures(f), self._rules(f))
        return {**t, "system": SYSTEM_PROMPT, "user": render_user_prompt(t)}

    def propose(self, f: Failure, history: Sequence[Attempt]) -> Candidate | None:
        t = self.task(f, history)
        done = self.backend.complete("function-body", t, t["system"], t["user"])
        body = agents.parse_patch(done.text)
        return Candidate(body, done.tokens, f"{self.backend.name}") if body else None
