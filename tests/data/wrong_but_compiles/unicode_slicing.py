"""Trap: Python strings are sequences of code points, not bytes or UTF-16 units or graphemes.

Byte-indexed Rust slicing either panics on a char boundary or cuts a different place.
"""


def length(s: str) -> int:
    return len(s)


def utf8_length(s: str) -> int:
    return len(s.encode("utf-8"))


def slice_chars(s: str, start: int, stop: int) -> str:
    return s[start:stop]


def char_at(s: str, i: int) -> str:
    return s[i]


def reverse(s: str) -> str:
    return s[::-1]


def first_n(s: str, n: int) -> str:
    return s[:n]


def upper(s: str) -> str:
    return s.upper()


def lower(s: str) -> str:
    return s.lower()


def code_points(s: str) -> list[int]:
    return [ord(c) for c in s]


def is_alpha(s: str) -> bool:
    return s.isalpha()


def truncate_with_ellipsis(s: str, limit: int) -> str:
    return s if len(s) <= limit else s[: limit - 1] + "…"
