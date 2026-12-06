"""Diagnostic and TODO records, plus the registry of every PY2RS code.

Codes are never ad hoc: `Collector.diag` and `Collector.todo` refuse unregistered codes.
Codes are frozen at 0.1.0 (append-only afterwards).

TODO marker format (the contract tools such as `find_span` rely on). Every unfinished construct
is a real Rust `todo!()` whose message is

    python2rust <ID> <CODE>: <construct> at <python file>:<python line>

for example `todo!("python2rust t3f9a1c2e PY2RS024: raise at m.py:12")`. `<ID>` is the stable TODO
id: `t` + 8 hex digits of sha256(code, construct, normalised snippet, enclosing item), with a
`-2`, `-3`... suffix for the n-th identical TODO inside the same enclosing item (so ids do not
depend on file order or line numbers). Statement and expression TODOs sit where the construct was;
item-level TODOs are a stub `fn py2rs_todo_<id>() { todo!("...") }`; an unmapped type is a
placeholder type `Py2rsUnmapped_<name> /* <same message> */` (no `todo!` fits in type position).
`Todo.rust_line` is the line of the `todo!(` token (or of the comment, for types).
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
    "PY2RS043": "Drift: a model field is parsed differently from Pydantic (types other than int/float/bool/str are not coerced; dates and Decimal accept other formats).",
    "PY2RS044": "Drift: Unicode-sensitive str methods (isdigit, lower, upper) follow Rust, not Python, rules.",
    "PY2RS045": "Drift: IndexError/KeyError/ValueError/ZeroDivisionError become panics instead of exceptions.",
    "PY2RS046": "Drift: float division by zero panics instead of raising ZeroDivisionError.",
    "PY2RS047": "Drift: sorting and min/max compare with partial_cmp; NaN ordering can differ from Python.",
    "PY2RS048": "A recursive or generic model needs manual work (Box indirection, schema recursion, type parameters).",
    "PY2RS049": "Drift: a field constraint is documented in the schema but not validated at deserialisation.",
    "PY2RS050": "The input exceeds a resource limit (size, nesting depth or parser memory); the affected part was not translated.",
    "PY2RS051": "An identifier was renamed (snake_case) or made raw (r#keyword) to be valid Rust.",
    "PY2RS052": "A test could not be translated to a Rust #[test]; it is listed as dropped.",
    "PY2RS053": "Drift: a test, or part of an assertion, was not translated (test.dropped): the Rust oracle is weaker.",
    "PY2RS054": "Python modules import each other in a cycle; the Rust modules reference each other too.",
    "PY2RS055": "A project import could not be resolved (missing module, unknown name or star import).",
    "PY2RS056": "Drift: Pydantic accepts integers beyond i64 and the Rust model rejects them; add ge/le bounds or set i64_models.",
    "PY2RS057": "Drift: an int stored where a float is annotated stays an int in Python (prints 3, serialises 3) but is a float in Rust (3.0).",
    "PY2RS058": "Drift: statements and values computed at import time run in py2rs_module_init() (once), not when the module is loaded.",
    "PY2RS059": "Drift: a generator whose elements can raise is evaluated eagerly; a short-circuiting consumer (any/all/next) may raise where Python stops early.",
    "PY2RS060": 'Python objects are Rc-based handles, so futures are not Send; set shared = "arc" for a multi-threaded async runtime.',
    "PY2RS061": "Drift: a recursive call may reach Python's recursion limit; generated Rust uses its native stack.",
    "PY2RS062": "A Python string literal contains a surrogate code point, which Rust strings cannot represent.",
    "PY2RS063": "Drift: this loop uses a snapshot; Python can raise RuntimeError if its dict or set changes during iteration.",
    "PY2RS064": "FastAPI Depends() requires wiring an Axum extractor or middleware layer before body/query extractors (401/403 before 422).",
    "PY2RS065": "FastAPI route lowered to #[utoipa::path]: note Axum implicit HEAD on GET and one routes!() call per distinct path.",
}
DRIFT_CODES = frozenset(
    {f"PY2RS04{i}" for i in (1, 2, 3, 4, 5, 6, 7, 9)}
    | {"PY2RS053", "PY2RS056", "PY2RS057", "PY2RS058", "PY2RS059", "PY2RS061", "PY2RS063"}
)
# Behaviour that is dropped or not enforced: an item with one of these is never counted as clean.
UNENFORCED = frozenset(
    {"PY2RS017", "PY2RS018", "PY2RS043", "PY2RS049", "PY2RS056", "PY2RS057", "PY2RS059", "PY2RS063"}
)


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

    id: str
    code: str
    line: int
    snippet: str
    marker: str
    kind: str
    construct: str
    enclosing: str
    review_reason: str | None = None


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
    _duplicates: dict[str, int] = field(default_factory=dict)
    unenforced: int = 0  # diagnostics from UNENFORCED so far (not counting PY2RS056)
    int_range: int = 0  # PY2RS056: the model reads Python's unbounded ints into i64

    @contextmanager
    def enclosing(self, name: str) -> Generator[None]:
        """Name the item being translated; it feeds stable TODO ids and drift de-duplication."""
        self._scope.append(name)
        try:
            yield
        finally:
            self._scope.pop()

    def snapshot(self) -> tuple:
        return (
            len(self.todos), len(self.diagnostics), set(self._seen_drift), dict(self._duplicates),
            self.unenforced, self.int_range,
        )  # fmt: skip

    def restore(self, snap: tuple) -> None:
        """Forget what lowering recorded since `snapshot()` (it is about to be done again)."""
        todos, diags, seen, dups, self.unenforced, self.int_range = snap
        del self.todos[todos:], self.diagnostics[diags:]
        self._seen_drift, self._duplicates = seen, dups

    def _snippet(self, node: ast.AST | None) -> str:
        """The source text of `node` (a generated node has none: its unparse stands in)."""
        if node is None:
            return ""
        try:
            text = ast.get_source_segment(self.source, node) or ""
        except IndexError, TypeError:
            try:
                text = ast.unparse(node)
            except Exception:  # a node the generator made up
                text = ""
        return text[:600]

    def mark(self) -> tuple[int, int, int]:
        return len(self.todos), self.unenforced, self.int_range

    def clean_since(self, mark: tuple[int, int, int], modulo_int_range: bool = False) -> bool:
        """No TODO and nothing dropped or unenforced since `mark`: only then is an item clean.
        `modulo_int_range` ignores PY2RS056 (the i64 limit of model ints)."""
        now = self.mark()
        return now[:2] == mark[:2] and (modulo_int_range or now[2] == mark[2])

    def diag(
        self,
        code: str,
        node: object,
        message: str | None = None,
        *,
        severity: str = "warning",
        construct: str | None = None,
        hint: str | None = None,
    ) -> None:
        if code not in DIAGNOSTIC_CODES:
            raise KeyError(f"unregistered diagnostic code {code}")
        line = getattr(node, "lineno", None) or getattr(node, "line", 0)  # an ast node or a Span
        col = getattr(node, "col_offset", None) or getattr(node, "col", 0)
        if code == "PY2RS056":
            self.int_range += 1
        else:
            self.unenforced += code in UNENFORCED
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

    def drift(self, code: str, node: object, what: str) -> None:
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
        snippet = self._snippet(node)
        enclosing = ".".join(self._scope)
        digest = "\0".join((code, construct, " ".join(snippet.split()), enclosing))
        base = "t" + hashlib.sha256(digest.encode()).hexdigest()[:8]
        nth = self._duplicates[base] = self._duplicates.get(base, 0) + 1
        todo_id = base if nth == 1 else f"{base}-{nth}"
        marker = f"python2rust {todo_id} {code}: {construct} at {self.file}:{line}"
        self.todos.append(
            PendingTodo(todo_id, code, line, snippet, marker, kind, construct, enclosing)
        )
        return marker
