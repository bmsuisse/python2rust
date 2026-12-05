"""Diagnostic and TODO records, plus the registry of every PY2RS code.

Codes are never ad hoc: `Collector.diag` and `Collector.todo` refuse unregistered codes.
Codes are frozen at 0.1.0 (append-only afterwards).
"""

from __future__ import annotations

import ast
import hashlib
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field

DIAGNOSTIC_CODES: dict[str, str] = {
    "PY2RS001": "The Python source has a syntax error; no Rust could be produced.",
    "PY2RS002": "The translator failed internally on this item; it was replaced by a todo!().",
    "PY2RS003": "This statement kind is not supported yet and became a todo!().",
    "PY2RS004": "This expression kind is not supported yet and became a todo!().",
    "PY2RS005": "A type annotation could not be mapped to Rust; an undefined placeholder type marks it.",
    "PY2RS006": "A parameter or return annotation is missing; the function cannot be translated.",
    "PY2RS007": "Any/object/unparameterised containers map to serde_json::Value (type information is lost).",
    "PY2RS008": "A union of several types became a generated #[serde(untagged)] enum.",
    "PY2RS009": "A type mapping is lossy (int | float -> f64, int Literal -> i64, default None -> Option).",
    "PY2RS010": "This import is not mapped yet; add it to import_map or library_map in the config.",
    "PY2RS011": "async def / await is not translated yet (planned for 0.2).",
    "PY2RS012": "try/except is not translated yet (planned for 0.2).",
    "PY2RS013": "Class methods and plain classes are not translated yet (planned for 0.2).",
    "PY2RS014": "A decorator was found; its runtime effect is not translated.",
    "PY2RS015": "*args/**kwargs became a Vec/IndexMap parameter; callers must pack their arguments.",
    "PY2RS016": "A default argument is filled in at each call site of a function in this module.",
    "PY2RS017": "A Field/validator constraint is recorded as a doc comment but not enforced.",
    "PY2RS018": "A model validator, computed property or nested Config class is not translated.",
    "PY2RS019": "A call or method could not be resolved (unknown callee or receiver type).",
    "PY2RS020": "This match pattern is not supported; the whole match became a todo!().",
    "PY2RS021": "A walrus (:=) in this position cannot be hoisted into a let binding.",
    "PY2RS022": "This f-string conversion or format spec is not supported.",
    "PY2RS023": "Slicing with this step is not supported.",
    "PY2RS024": "raise is not translated yet (exceptions are planned for 0.2).",
    "PY2RS025": "with/async with is not translated yet (planned for 0.2).",
    "PY2RS026": "Nested function and class definitions are not translated yet.",
    "PY2RS027": "Generators (yield) are not translated yet.",
    "PY2RS028": "global/nonlocal is not translated.",
    "PY2RS029": "An attribute could not be resolved on this value.",
    "PY2RS030": "The function matches a review pattern and needs human review.",
    "PY2RS031": "rustfmt was unavailable or failed; the output is unformatted.",
    "PY2RS032": "A module-level value cannot be expressed as a Rust const or static.",
    "PY2RS033": "A mutable default argument is shared between calls in Python; here it is not.",
    "PY2RS034": "Argument unpacking (*xs, **kw) at a call site is not supported.",
    "PY2RS035": "This comprehension shape or loop target is not supported.",
    "PY2RS036": "The truthiness or boolean operation needs a known type; the type is unknown.",
    "PY2RS037": "An Enum member value is not supported.",
    "PY2RS038": "This operator or operand combination is not supported.",
    "PY2RS039": "A for-loop target is used after the loop; Rust scoping differs.",
    "PY2RS040": "A mutable container is aliased and then mutated; Rust clones, Python shares.",
    "PY2RS041": "Drift: int is i64 while Python ints are unbounded; overflow panics (checked) or wraps (wrapping/native).",
    "PY2RS042": "Drift: str(float)/repr/format are emulated by the runtime crate and may differ in rare cases.",
    "PY2RS043": 'Drift: deserialisation is strict; Pydantic\'s lax coercion ("25" -> 25) is not reproduced.',
    "PY2RS044": "Drift: Unicode-sensitive str methods (isdigit, lower, upper) follow Rust, not Python, rules.",
    "PY2RS045": "Drift: IndexError/KeyError/ValueError/ZeroDivisionError become panics instead of exceptions.",
    "PY2RS046": "Drift: float division by zero yields inf/nan instead of raising ZeroDivisionError.",
    "PY2RS047": "Drift: sorting and min/max compare with partial_cmp; NaN ordering can differ from Python.",
    "PY2RS048": "A recursive or generic model needs manual work (Box indirection, schema recursion, type parameters).",
    "PY2RS049": "Drift: a field constraint is documented in the schema but not validated at deserialisation.",
    "PY2RS050": "The input exceeds a resource limit (size, nesting depth or parser memory); the affected part was not translated.",
}
DRIFT_CODES = frozenset({f"PY2RS04{i}" for i in (1, 2, 3, 4, 5, 6, 7, 9)})


@dataclass(frozen=True)
class Diagnostic:
    code: str
    severity: str  # "error" | "warning" | "info"
    message: str
    file: str
    line: int
    col: int
    construct: str | None = None
    hint: str | None = None


@dataclass(frozen=True)
class Todo:
    id: str
    code: str
    file: str
    line: int
    python_snippet: str
    rust_context: str
    rust_line: int
    kind: str
    needs_review: bool
    review_reason: str | None


@dataclass
class PendingTodo:
    """A TODO before the final Rust text exists (its Rust line is found after emission)."""

    code: str
    line: int
    snippet: str
    marker: str
    kind: str
    construct: str
    enclosing: str
    review_reason: str | None = None

    def stable_id(self) -> str:
        """Hash of (construct, normalised snippet, enclosing item): survives re-translation."""
        text = "\0".join(
            (self.code, self.construct, " ".join(self.snippet.split()), self.enclosing)
        )
        return "t" + hashlib.sha256(text.encode()).hexdigest()[:8]


def rust_escape(text: str) -> str:
    """Escape text for use inside a Rust string literal."""
    out: list[str] = []
    for ch in text:
        if ch in '\\"':
            out.append("\\" + ch)
        elif ch in "\n\r\t\0":
            out.append({"\n": "\\n", "\r": "\\r", "\t": "\\t", "\0": "\\0"}[ch])
        elif ord(ch) < 32 or ord(ch) == 127:
            out.append(f"\\u{{{ord(ch):x}}}")
        else:
            out.append(ch)
    return "".join(out)


@dataclass
class Collector:
    """Per-translation sink for diagnostics and TODOs (no global state)."""

    file: str
    source: str
    diagnostics: list[Diagnostic] = field(default_factory=list)
    todos: list[PendingTodo] = field(default_factory=list)
    _scope: list[str] = field(default_factory=list)
    _seen_drift: set[tuple[str, str]] = field(default_factory=set)

    @contextmanager
    def enclosing(self, name: str) -> Generator[None]:
        """Name the item being translated; it feeds stable TODO ids and drift de-duplication."""
        self._scope.append(name)
        try:
            yield
        finally:
            self._scope.pop()

    def diag(
        self,
        code: str,
        node: ast.AST | None,
        message: str | None = None,
        *,
        severity: str = "warning",
        construct: str | None = None,
        hint: str | None = None,
    ) -> None:
        if code not in DIAGNOSTIC_CODES:
            raise KeyError(f"unregistered diagnostic code {code}")
        line, col = getattr(node, "lineno", 0), getattr(node, "col_offset", 0)
        self.diagnostics.append(
            Diagnostic(
                code,
                severity,
                message or DIAGNOSTIC_CODES[code],
                self.file,
                line,
                col,
                construct,
                hint,
            )
        )

    def drift(self, code: str, node: ast.AST | None, what: str) -> None:
        """Info diagnostic for a place where Rust behaviour can differ; once per code and item."""
        key = (code, ".".join(self._scope))
        if key not in self._seen_drift:
            self._seen_drift.add(key)
            self.diag(
                code, node, f"{DIAGNOSTIC_CODES[code]} ({what})", severity="info", construct=what
            )

    def todo(
        self,
        code: str,
        node: ast.AST | None,
        construct: str,
        *,
        kind: str = "stmt",
        hint: str | None = None,
    ) -> str:
        """Record a TODO and return the marker text that goes inside `todo!("...")`."""
        line = getattr(node, "lineno", 0)
        self.diag(
            code, node, f"{DIAGNOSTIC_CODES[code]} ({construct})", construct=construct, hint=hint
        )
        marker = f"python2rust {code}: {construct} at {self.file}:{line}"
        snippet = (ast.get_source_segment(self.source, node) or "") if node is not None else ""
        self.todos.append(
            PendingTodo(code, line, snippet[:600], marker, kind, construct, ".".join(self._scope))
        )
        return marker
