"""`constructs`: which Python constructs the translator handles, as reported by the core.

The core owns this truth: it exports `CONSTRUCTS`, a list of
`{"id", "description", "status", "phase", "note"}` records. python2rust makes no support claims of
its own. If the core does not export the list, the known construct ids are shown with status
`unknown` and a note saying so; measure with `coverage` instead.
"""

from __future__ import annotations

from typing import Any

from python2rust._core import get_core
from python2rust.ops import envelope

# Construct ids and descriptions only. No status: that comes from the core.
_KNOWN: list[tuple[str, str]] = [
    ("module-constant", "annotated module-level constants"),
    ("function", "annotated def with scalar, list, dict and Optional types"),
    ("dataclass", "@dataclass and plain annotated classes"),
    ("typeddict-namedtuple", "TypedDict and NamedTuple"),
    ("enum", "enum.Enum, StrEnum and Literal[...]"),
    ("pydantic-model", "pydantic BaseModel with Field constraints"),
    ("exception-class", "Exception subclasses"),
    ("control-flow", "if / for / while / break / continue"),
    ("comprehension", "list, set and dict comprehensions and generator expressions"),
    ("fstring", "f-strings and str.format"),
    ("try-except", "try / except / finally"),
    ("async-await", "async def / await / async with / async for"),
    ("walrus", "named expressions (:=)"),
    ("match-statement", "match / case"),
    ("lambda-closure", "lambda and nested functions"),
    ("with-statement", "context managers"),
    ("library-calls", "calls into mapped stdlib or third-party modules"),
    ("generics", "PEP 695 generics and type aliases"),
    ("kwargs-args", "*args / **kwargs forwarding"),
    ("dynamic-attr", "getattr / setattr / hasattr with computed names"),
    ("eval-exec", "eval / exec / globals() / __import__"),
]

FALLBACK_NOTE = (
    "this core does not export CONSTRUCTS, so support status is unknown; "
    "run `python2rust coverage PATH` to measure what translates"
)


def constructs_doc() -> dict[str, Any]:
    custom = getattr(get_core(), "CONSTRUCTS", None)
    if custom is not None:
        rows = [
            {"phase": "-", "note": "", **(r if isinstance(r, dict) else dict(r))} for r in custom
        ]
        return envelope("constructs", source="core", note="", constructs=rows)
    rows = [
        {"id": i, "description": d, "status": "unknown", "phase": "-", "note": ""}
        for i, d in _KNOWN
    ]
    return envelope("constructs", source="fallback", note=FALLBACK_NOTE, constructs=rows)


def constructs_text(doc: dict[str, Any]) -> str:
    rows = doc["constructs"]
    w = max((len(r["id"]) for r in rows), default=0)
    lines = [f"{r['id']:<{w}}  {r['status']:<14} {r['phase']:<3} {r['description']}" for r in rows]
    if doc["note"]:
        lines += ["", f"note: {doc['note']}"]
    return "\n".join(lines) + "\n"
