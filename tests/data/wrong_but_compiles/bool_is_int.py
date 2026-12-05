"""Trap: bool is a subclass of int (True == 1, True + True == 2) and prints as True / False.

Rust's bool does not convert to an integer, hashes apart from 1, and displays as true / false.
"""


def sum_flags(xs: list[bool]) -> int:
    return sum(xs)


def true_plus_true(a: bool, b: bool) -> int:
    return a + b


def pick(xs: list[str], flag: bool) -> str:
    return xs[flag]


def scale(flag: bool, n: int) -> int:
    return flag * n


def equals_one(x: bool) -> bool:
    return x == 1


def is_int_instance(x: bool) -> bool:
    return isinstance(x, int)


def mixed_keys(a: int, b: bool) -> dict[int, str]:
    # 1 and True are the same dictionary key: the second assignment overwrites the first.
    d: dict[int, str] = {}
    d[a] = "int"
    d[b] = "bool"
    return d


def bool_text(x: bool) -> str:
    return str(x)


def count_true_ints(xs: list[int]) -> int:
    return len([x for x in xs if x == True])  # noqa: E712


def biggest(a: bool, b: int) -> int:
    return max(a, b)
