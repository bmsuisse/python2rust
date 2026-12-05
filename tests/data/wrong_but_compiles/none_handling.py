"""Trap: None is a value that flows through `or`, f-strings, dict lookups and implicit returns.

Option<T> forces the choice that Python leaves implicit, and `x or d` is not `x.unwrap_or(d)`.
"""


def or_default(x: int | None, default: int) -> int:
    return x or default


def explicit_default(x: int | None, default: int) -> int:
    return x if x is not None else default


def text_of(x: int | None) -> str:
    return f"{x}"


def stored_none(d: dict[str, int | None], key: str) -> int | None:
    return d.get(key, 0)


def count_nones(xs: list[int | None]) -> int:
    return sum(1 for x in xs if x is None)


def equal_options(a: int | None, b: int | None) -> bool:
    return a == b


def implicit_return(x: int) -> int | None:
    if x > 0:
        return x
    return None


def length_or_minus_one(s: str | None) -> int:
    return -1 if s is None else len(s)


def first_non_none(xs: list[int | None]) -> int | None:
    for x in xs:
        if x is not None:
            return x
    return None


def sum_ignoring_none(xs: list[int | None]) -> int:
    return sum(x for x in xs if x is not None)


def none_is_not_zero(x: int | None) -> list[bool]:
    return [x is None, x == 0, not x]
