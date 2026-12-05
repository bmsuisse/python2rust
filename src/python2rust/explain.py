"""`explain CODE`: what a diagnostic means, why it happens, how to fix it, with an example."""

from __future__ import annotations

from typing import Any

from python2rust._core import get_core
from python2rust.errors import UsageError
from python2rust.ops import envelope

# Hand-written explanations for the documented codes. A code the core defines but this table
# does not know still explains itself from the core's one-line text (documented = false).
_DOCS: dict[str, dict[str, Any]] = {
    "PY2RS001": {
        "why": "The translator has no rule for this Python construct yet. It will not guess: the "
        "construct became a todo!() so the Rust still compiles but fails loudly if reached.",
        "fix": "Read the todo's python_snippet and rust_context, write the Rust by hand inside the "
        "todo!() span, keep the signature, then run `python2rust check`.",
        "example": {
            "python": "def total(xs: list[int]) -> int:\n    return sum(x for x in xs if x > 0)",
            "rust_before": 'pub fn total(xs: Vec<i64>) -> i64 {\n    todo!("python2rust: total")\n}',
            "rust_after": "pub fn total(xs: Vec<i64>) -> i64 {\n    xs.into_iter().filter(|x| *x > 0).sum()\n}",
        },
    },
    "PY2RS002": {
        "why": "ast.parse rejected the file (python2rust parses with the Python 3.14 grammar), so "
        "nothing could be translated.",
        "fix": "Fix the syntax error at the reported line, or run the file through the Python "
        "version it was written for. Nothing else in the file is reported until it parses.",
        "example": {
            "python": "def f(x: int) -> int\n    return x",
            "rust_before": "// no output: the file does not parse",
            "rust_after": "pub fn f(x: i64) -> i64 {\n    x\n}",
        },
    },
    "PY2RS003": {
        "why": "A parameter, return value or field has no annotation, or an annotation with no Rust "
        "equivalent (Any, a forward reference that cannot be resolved). The Rust type is a placeholder.",
        "fix": "Add a precise annotation in the Python source and re-translate; or, if the Python "
        "cannot change, replace the placeholder type in the Rust by hand.",
        "example": {
            "python": "def scale(x, k: float):\n    return x * k",
            "rust_before": "pub fn scale(x: (), k: f64) -> () { /* ... */ }",
            "rust_after": "pub fn scale(x: f64, k: f64) -> f64 {\n    x * k\n}",
        },
    },
    "PY2RS004": {
        "why": "An import has no entry in the library map, so the Rust path (crate::item) is unknown.",
        "fix": "Add the module to `library_map` / `import_map` in your config file (--config) and "
        "re-translate, or write the `use` line by hand.",
        "example": {
            "python": "import humanize\n\ndef size(n: int) -> str:\n    return humanize.naturalsize(n)",
            "rust_before": '// unmapped import: humanize\nfn size(n: i64) -> String { todo!("humanize") }',
            "rust_after": "use humansize::{format_size, DECIMAL};\n\nfn size(n: i64) -> String {\n    format_size(n as u64, DECIMAL)\n}",
        },
    },
    "PY2RS005": {
        "why": "The code uses a dynamic feature (eval, exec, getattr with a computed name, **kwargs "
        "forwarding, ...) that has no static Rust form. Silently dropping it would change behaviour.",
        "fix": "Redesign by hand: replace getattr with a match on the known names, **kwargs with a "
        "struct or HashMap, eval/exec with an explicit function. Then run `python2rust check`.",
        "example": {
            "python": "def get(obj, name: str):\n    return getattr(obj, name)",
            "rust_before": 'todo!("dynamic getattr")',
            "rust_after": 'match name {\n    "id" => obj.id.into(),\n    "title" => obj.title.clone().into(),\n    _ => return Err(Error::UnknownField(name.into())),\n}',
        },
    },
    "PY2RS006": {
        "why": "The translation may be complete, but the code touches an area configured as sensitive "
        "(authentication, cryptography, subprocesses, ...), where a plausible-looking port can be "
        "subtly wrong.",
        "fix": "Have a human or a stronger model review the Rust against the Python. Adjust "
        "`review_patterns` in your config to change what is flagged.",
        "example": {
            "python": "import hashlib\n\ndef digest(b: bytes) -> str:\n    return hashlib.sha256(b).hexdigest()",
            "rust_before": "// needs_review: uses hashlib\npub fn digest(b: &[u8]) -> String { /* ... */ }",
            "rust_after": "// reviewed: output is lowercase hex, same as hexdigest()\npub fn digest(b: &[u8]) -> String {\n    hex::encode(Sha256::digest(b))\n}",
        },
    },
    "PY2RS007": {
        "why": "rustfmt could not parse the generated Rust, usually because of an earlier translation "
        "bug. The unformatted text was written anyway so nothing is lost.",
        "fix": "Run `python2rust check` on the output to see the syntax error and its Python line, "
        "fix the offending span, or re-translate with --no-fmt to inspect the raw output.",
        "example": {
            "python": "x: int = 1",
            "rust_before": "pub const X: i64 = ;",
            "rust_after": "pub const X: i64 = 1;",
        },
    },
}


def normalize_code(raw: str) -> str:
    """Accept `PY2RS001`, `py2rs001`, `PY2RS1`, `001` and `1`."""
    s = raw.strip().upper()
    s = s.removeprefix("PY2RS").lstrip("-_ ")
    return f"PY2RS{int(s):03d}" if s.isdigit() else raw.strip().upper()


def codes() -> dict[str, str]:
    from python2rust.contract import CODES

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
