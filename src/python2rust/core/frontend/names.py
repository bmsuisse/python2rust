"""Identifier handling: Rust keyword mangling and snake_case / CamelCase conversion."""

from __future__ import annotations

import re

RUST_KEYWORDS = frozenset(
    [
        "as",
        "async",
        "await",
        "break",
        "const",
        "continue",
        "crate",
        "dyn",
        "else",
        "enum",
        "extern",
        "false",
        "fn",
        "for",
        "if",
        "impl",
        "in",
        "let",
        "loop",
        "match",
        "mod",
        "move",
        "mut",
        "pub",
        "ref",
        "return",
        "self",
        "Self",
        "static",
        "struct",
        "super",
        "trait",
        "true",
        "type",
        "unsafe",
        "use",
        "where",
        "while",
        "abstract",
        "become",
        "box",
        "do",
        "final",
        "macro",
        "override",
        "priv",
        "try",
        "typeof",
        "unsized",
        "virtual",
        "yield",
        "gen",
        "union",
    ]
)
_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+|[^\W_]+", re.UNICODE)


def _words(name: str) -> list[str]:
    return _WORD.findall(name)


NOT_RAW = frozenset({"self", "Self", "super", "crate"})  # the only keywords that cannot be `r#`


def mangle(name: str) -> str:
    """Make `name` a legal Rust identifier: keywords become raw identifiers (`r#type`)."""
    if not name or name == "_":  # `_` alone is not an identifier in Rust
        return "underscore_"
    if name[0].isdigit():
        name = "_" + name
    if name in NOT_RAW:
        return name + "_"
    return f"r#{name}" if name in RUST_KEYWORDS else name


def wire_name(rust: str) -> str:
    """The name serde uses for a field: raw identifiers lose their `r#`."""
    return rust.removeprefix("r#")


def fn_name(name: str) -> str:
    """Function names stay as written when they are valid Rust; CamelCase-looking ones are snake_cased."""
    if re.fullmatch(r"[^\W\d]\w*", name) and name == name.lower():
        return mangle(name)
    return snake(name)


def snake(name: str) -> str:
    """`getHTTPResponse` -> `get_http_response`; leading underscores are dropped."""
    stripped = name.lstrip("_")
    if stripped.lower() == stripped:  # already lower case (any script): keep as written
        return mangle(stripped or "_")
    words = _words(stripped)
    return mangle("_".join(w.lower() for w in words) if words else name.strip("_") or "_")


def camel(name: str) -> str:
    """`in_progress`/`IN_PROGRESS` -> `InProgress`; already-CamelCase names are kept."""
    stripped = name.lstrip("_")
    if stripped and "_" not in stripped and not stripped.isupper() and stripped[0].isupper():
        return mangle(stripped)
    words = _words(stripped)
    return mangle("".join(w[:1].upper() + w[1:].lower() for w in words) if words else "Unnamed")


def const_name(name: str) -> str:
    return mangle("_".join(w.upper() for w in _words(name.lstrip("_"))) or name)


def variant_name(value: str, index: int, taken: set[str]) -> str:
    """CamelCase variant for an arbitrary string value (Literal members, Enum values)."""
    words = [w for w in re.split(r"[^0-9A-Za-z]+", value) if w]
    base = "".join(w[:1].upper() + w[1:] for w in words) or f"Variant{index}"
    if base[0].isdigit():
        base = "V" + base
    base = mangle(base)
    while base in taken:
        base += str(index)
    taken.add(base)
    return base
