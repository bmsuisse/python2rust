"""`explain CODE`: what a diagnostic means, why it happens, how to fix it, with an example."""

from __future__ import annotations

from typing import Any

from python2rust._core import get_core
from python2rust.cli.ops import envelope
from python2rust.errors import UsageError

# Hand-written explanations for the documented codes. A code the core defines but this table
# does not know still explains itself from the core's one-line text (documented = false).
_DOCS: dict[str, dict[str, Any]] = {
    "PY2RS001": {
        "why": "ast.parse rejected the file (python2rust parses with the Python 3.14 grammar), so "
        "no Rust could be produced; the output is a one-line comment holding the error.",
        "fix": "Fix the syntax error at the reported line, or run the file through the Python "
        "version it was written for. Nothing else in the file is reported until it parses.",
        "example": {
            "python": "def f(x: int) -> int\n    return x",
            "rust_before": "// python2rust PY2RS001: syntax error: expected ':' (m.py)",
            "rust_after": "pub fn f(x: i64) -> i64 {\n    x\n}",
        },
    },
    "PY2RS003": {
        "why": "This statement kind has no translation yet. It will not guess: it became a "
        "todo!() whose message carries the TODO id, so the Rust fails loudly if reached.",
        "fix": "Read the todo's python_snippet and rust_context, write the Rust for that one "
        "statement, submit it with `python2rust apply ID --patch FILE`, then run `python2rust check`.",
        "example": {
            "python": "def f(xs: list[int]) -> int:\n    for x in xs:\n        pass\n    else:\n        return 1\n    return 0",
            "rust_before": 'todo!("python2rust t74c171c3 PY2RS003: for/else at m.py:2");',
            "rust_after": "for _x in xs {}\nreturn 1; // no `break`, so the else branch always runs",
        },
    },
    "PY2RS004": {
        "why": "This expression kind (or a name that cannot be resolved, for example an unmapped "
        "import) has no translation yet and became a todo!().",
        "fix": "If the name comes from an unmapped import, add it to `library_map` / `import_map` in "
        "your config (--config) and re-translate; otherwise write the expression by hand with "
        "`python2rust apply ID --patch FILE`.",
        "example": {
            "python": "import humanize\n\ndef size(n: int) -> str:\n    return humanize.naturalsize(n)",
            "rust_before": 'todo!("python2rust t9004bbb4 PY2RS004: unresolved name humanize at m.py:4")',
            "rust_after": "humansize::format_size(n as u64, humansize::DECIMAL)",
        },
    },
    "PY2RS005": {
        "why": "A type annotation has no Rust mapping. An undefined placeholder type "
        "(`Py2rsUnmapped_<name>`) marks the place, so `cargo check` reports it as unresolved-type "
        "until it is replaced. This TODO has no todo!() to patch.",
        "fix": "Map the type in `type_map` in your config and re-translate, or define the type "
        "yourself in the Rust file.",
        "example": {
            "python": "def g(x: Frob) -> int:\n    return 1",
            "rust_before": "pub fn g(x: Py2rsUnmapped_Frob) -> i64 { 1 }",
            "rust_after": 'pub fn g(x: Frob) -> i64 { 1 }  // with `type_map = { Frob = "Frob" }`',
        },
    },
    "PY2RS006": {
        "why": "A parameter or return annotation is missing, so the Rust signature cannot be "
        "written. The whole function became a stub `fn py2rs_todo_<id>() { todo!(...) }`.",
        "fix": "Add precise annotations in the Python source and re-translate (preferred), or "
        "write the whole function in Rust with `python2rust apply ID --patch FILE`.",
        "example": {
            "python": "def scale(x, k: float):\n    return x * k",
            "rust_before": 'fn py2rs_todo_te64483ba() {\n    todo!("python2rust te64483ba PY2RS006: missing annotation for parameter x of scale() at m.py:1")\n}',
            "rust_after": "def scale(x: float, k: float) -> float:  # then re-translate",
        },
    },
    "PY2RS007": {
        "why": "Any, object or an unparameterised list/dict maps to serde_json::Value, so type "
        "information is lost (informational: the Rust compiles).",
        "fix": "Give the Python a precise type (`list[int]` instead of `list`) and re-translate.",
        "example": {
            "python": "def f(x: list) -> int:\n    return 1",
            "rust_before": "pub fn f(x: Vec<serde_json::Value>) -> i64 { 1 }",
            "rust_after": "pub fn f(x: Vec<i64>) -> i64 { 1 }",
        },
    },
    "PY2RS010": {
        "why": "An import is not mapped to a Rust crate or module; every use of the imported name "
        "becomes a TODO.",
        "fix": "Add the module to `library_map` / `import_map` in your config file (--config) and "
        "re-translate, or write the `use` line by hand.",
        "example": {
            "python": "import humanize",
            "rust_before": 'fn py2rs_todo_tdb0782a0() {\n    todo!("python2rust tdb0782a0 PY2RS010: import humanize at m.py:1")\n}',
            "rust_after": "use humansize::{format_size, DECIMAL};",
        },
    },
    "PY2RS019": {
        "why": "A call or method could not be resolved: unknown callee, or a receiver whose type "
        "is not known. It became a todo!() instead of a guess.",
        "fix": "If it is a library call, add it to `library_map` in your config; otherwise write the "
        "Rust for the call with `python2rust apply ID --patch FILE`.",
        "example": {
            "python": "def get(o: Item, name: str) -> str:\n    return getattr(o, name)",
            "rust_before": 'todo!("python2rust teb7ba511 PY2RS019: call to unknown function getattr() at m.py:15");',
            "rust_after": 'match name {\n    "id" => o.id.to_string(),\n    _ => String::new(),\n}',
        },
    },
    "PY2RS041": {
        "why": "Drift, not an error: Python ints are unbounded, Rust's i64 is not. With the default "
        '`int_overflow = "checked"` an overflow panics; `wrapping` and `native` wrap silently. '
        "The Rust compiles and agrees with Python for every value that fits.",
        "fix": "Decide per call site whether values can exceed i64. If they can, use a wider "
        "type or a bigint crate by hand; otherwise keep the checked arithmetic and add a test.",
        "example": {
            "python": "def add(a: int, b: int) -> int:\n    return a + b",
            "rust_before": "pub fn add(a: i64, b: i64) -> i64 {\n    rt::add(a, b)  // panics on overflow\n}",
            "rust_after": "pub fn add(a: i64, b: i64) -> i64 {\n    rt::add(a, b)  // reviewed: inputs are small\n}",
        },
    },
    "PY2RS064": {
        "why": "FastAPI runs `Depends(...)` before parsing query/body parameters. Axum runs extractors "
        "in parameter order, so placing `Json<T>` or `Query<T>` before auth leaks 422 to anonymous callers.",
        "fix": "Mount auth/caller dependencies as a route-group middleware layer or place the auth "
        "extractor parameter BEFORE `Query`, `Path`, `Json`, and `Multipart` extractors.",
        "example": {
            "python": "@router.post('/items')\nasync def create(body: ItemIn, user: User = Depends(require_user)) -> ItemOut: ...",
            "rust_before": "pub async fn create(Json(body): Json<ItemIn>, user: AuthUser) -> Result<Json<ItemOut>, ApiError> { ... }",
            "rust_after": "pub async fn create(user: AuthUser, Json(body): Json<ItemIn>) -> Result<Json<ItemOut>, ApiError> { ... }",
        },
    },
    "PY2RS065": {
        "why": "Axum automatically registers a HEAD handler for every GET route (unlike FastAPI), "
        "and utoipa-axum panics at runtime on startup if a single `routes!(a, b)` call combines "
        'handlers with different `path = "..."` strings.',
        "fix": "Register each distinct path in its own `.routes(routes!(...))` call (only group "
        "different HTTP methods on the same path) and mount an explicit HEAD handler if behavior differs.",
        "example": {
            "python": "@router.get('/items')\ndef list_items(): ...\n@router.get('/items/{id}')\ndef get_item(id: str): ...",
            "rust_before": "OpenApiRouter::new().routes(routes!(list_items, get_item)) // panics at startup!",
            "rust_after": "OpenApiRouter::new().routes(routes!(list_items)).routes(routes!(get_item))",
        },
    },
}


def normalize_code(raw: str) -> str:
    """Accept `PY2RS001`, `py2rs001`, `PY2RS1`, `001` and `1`."""
    s = raw.strip().upper()
    s = s.removeprefix("PY2RS").lstrip("-_ ")
    return f"PY2RS{int(s):03d}" if s.isdigit() else raw.strip().upper()


def codes() -> dict[str, str]:
    from python2rust.report.contract import CODES

    contract = {code: f"[contract, {sev}] {text}" for code, (sev, text) in CODES.items()}
    return dict(sorted({**get_core().DIAGNOSTIC_CODES, **contract}.items()))


def explain_doc(raw_code: str) -> dict[str, Any]:
    table = codes()
    code = normalize_code(raw_code)
    if code not in table:
        raise UsageError(f"unknown diagnostic code {raw_code!r}; known codes: {', '.join(table)}")
    doc = _DOCS.get(code)
    return envelope(
        "explain",
        code=code,
        summary=table[code],
        documented=doc is not None,
        why=doc["why"] if doc else table[code],
        fix=doc["fix"]
        if doc
        else (
            "Find the diagnostic's location in the translate output, read its hint, fix the Rust or "
            "the Python source, then re-run `python2rust translate` and `python2rust check`."
        ),
        example=doc["example"] if doc else None,
    )


def explain_text(doc: dict[str, Any]) -> str:
    out = [f"{doc['code']}: {doc['summary']}", "", f"Why: {doc['why']}", "", f"Fix: {doc['fix']}"]
    if (ex := doc["example"]) is not None:
        out += [
            "",
            "Python:",
            ex["python"],
            "",
            "Rust before:",
            ex["rust_before"],
            "",
            "Rust after:",
            ex["rust_after"],
        ]
    return "\n".join(out) + "\n"
