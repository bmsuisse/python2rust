"""Trap: every value has a truth value, and `and` / `or` return an operand, not a bool.

`s or default` and `if not items` have no one-to-one Rust form and are easily mistranslated.
"""


def or_default(s: str, default: str) -> str:
    return s or default


def and_chain(a: int, b: int) -> int:
    return a and b


def or_chain(a: int, b: int, c: int) -> int:
    return a or b or c


def is_empty(xs: list[int]) -> bool:
    return not xs


def truthy_list(xs: list[int]) -> list[bool]:
    return [bool(x) for x in xs]


def truthy_strings(xs: list[str]) -> list[bool]:
    return [bool(x) for x in xs]


def truthy_floats(xs: list[float]) -> list[bool]:
    return [bool(x) for x in xs]


def all_any(xs: list[bool]) -> list[bool]:
    return [all(xs), any(xs)]


def dict_truth(d: dict[str, int]) -> str:
    return "full" if d else "empty"


def count_nonempty(items: list[str]) -> int:
    return sum(1 for i in items if i)


def first_truthy(items: list[str]) -> str:
    for i in items:
        if i:
            return i
    return "<none>"
