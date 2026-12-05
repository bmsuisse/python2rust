"""Trap: *args / **kwargs, keyword-only and positional-only parameters, star-unpacking.

Translations that flatten these into fixed parameter lists compile but drop or reorder values.
"""


def total(*args: int) -> int:
    return sum(args)


def join_parts(sep: str, *parts: str) -> str:
    return sep.join(parts)


def describe(**kwargs: int) -> list[str]:
    return [f"{k}={v}" for k, v in kwargs.items()]


def forward(*args: int, **kwargs: int) -> list[str]:
    return [str(len(args)), *describe(**kwargs)]


def merge_defaults(a: int, b: int = 2, *rest: int, c: int = 10, **extra: int) -> dict[str, int]:
    out = {"a": a, "b": b, "c": c, "rest": sum(rest)}
    out.update(extra)
    return out


def positional_only(a: int, /, b: int = 5) -> int:
    return a * 10 + b


def split_first(xs: list[int]) -> list[object]:
    first, *rest = xs
    return [first, rest]


def split_ends(xs: list[int]) -> list[object]:
    first, *middle, last = xs
    return [first, middle, last]
