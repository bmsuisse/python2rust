"""`constructs`: the Python constructs python2rust knows about, with status and phase.

Status values: `supported` (translated), `partial` (translated for the common shape, TODO for the
rest), `planned` (on the roadmap, emits a TODO today), `todo-by-design` (never translated
automatically; always a TODO plus a diagnostic). If the core exports its own `CONSTRUCTS` list it
replaces this table, so the numbers stay in sync with what is actually implemented.
"""

from __future__ import annotations

from typing import Any

from python2rust._core import get_core
from python2rust.ops import envelope

# (id, description, status, phase, note)
_TABLE: list[tuple[str, str, str, str, str]] = [
    ("module-constant", "Annotated module-level constants", "supported", "P0", ""),
    (
        "function-simple",
        "Annotated def with scalar/list/dict/Optional types",
        "partial",
        "P0",
        "bodies beyond expressions and simple control flow become TODO",
    ),
    ("dataclass", "@dataclass and plain annotated classes -> struct", "supported", "P0", ""),
    ("typeddict-namedtuple", "TypedDict and NamedTuple -> struct", "supported", "P0", ""),
    (
        "enum",
        "enum.Enum / StrEnum / Literal[...] -> enum",
        "supported",
        "P0",
        "int-valued Literal is a TODO",
    ),
    (
        "pydantic-model",
        "pydantic BaseModel with Field constraints -> serde struct",
        "partial",
        "P0",
        "validators beyond Field constraints are TODO",
    ),
    ("exception-class", "Exception subclasses -> error enum/struct", "planned", "P1", ""),
    ("if-for-while", "if / for / while / break / continue", "planned", "P1", ""),
    (
        "comprehension",
        "list/set/dict comprehensions and generator expressions",
        "planned",
        "P1",
        "",
    ),
    ("fstring", "f-strings and str.format", "planned", "P1", ""),
    ("try-except", "try / except / finally -> Result and ?", "planned", "P2", ""),
    ("async-await", "async def / await / async with / async for", "planned", "P2", ""),
    ("walrus", "named expressions (:=)", "planned", "P2", ""),
    ("match-statement", "match / case structural patterns", "planned", "P2", ""),
    ("lambda-closure", "lambda and nested functions", "planned", "P2", ""),
    ("with-statement", "context managers", "planned", "P2", ""),
    (
        "stdlib-calls",
        "calls into mapped stdlib/third-party modules (library_map)",
        "partial",
        "P1",
        "unmapped imports are a TODO (see config)",
    ),
    ("generics", "PEP 695 generics and type aliases", "planned", "P3", ""),
    ("kwargs-args", "*args / **kwargs forwarding", "todo-by-design", "-", "no static Rust form"),
    (
        "dynamic-attr",
        "getattr / setattr / hasattr with computed names",
        "todo-by-design",
        "-",
        "no static Rust form",
    ),
    ("eval-exec", "eval / exec / globals() / __import__", "todo-by-design", "-", ""),
    (
        "metaclass-monkeypatch",
        "metaclasses, __getattr__, monkeypatching, type() construction",
        "todo-by-design",
        "-",
        "",
    ),
    (
        "shared-mutation",
        "aliased mutable state across closures or threads",
        "todo-by-design",
        "-",
        "ownership cannot be inferred safely",
    ),
]


def constructs_doc() -> dict[str, Any]:
    custom = getattr(get_core(), "CONSTRUCTS", None)
    rows = (
        custom
        if custom is not None
        else [dict(id=i, description=d, status=s, phase=p, note=n) for i, d, s, p, n in _TABLE]
    )
    return envelope("constructs", constructs=list(rows))


def constructs_text(doc: dict[str, Any]) -> str:
    rows = doc["constructs"]
    w = max(len(r["id"]) for r in rows)
    return (
        "\n".join(
            f"{r['id']:<{w}}  {r['status']:<14} {r['phase']:<3} {r['description']}" for r in rows
        )
        + "\n"
    )
