"""Trap: `a < b < c` means `a < b and b < c` with b evaluated once, and it short-circuits.

Translated as `(a < b) < c` it compares a bool with a number (a type error in Rust, or worse).
"""


def in_range(a: int, b: int, c: int) -> bool:
    return a < b < c


def all_equal(a: int, b: int, c: int) -> bool:
    return a == b == c


def between_inclusive(lo: int, x: int, hi: int) -> bool:
    return lo <= x <= hi


def mixed_directions(a: int, b: int, c: int) -> bool:
    return a < b >= c


def not_equal_chain(a: int, b: int, c: int) -> bool:
    return a == b != c


def evaluated_once(x: int) -> list[object]:
    calls: list[int] = []

    def middle() -> int:
        calls.append(1)
        return x

    result = 0 < middle() < 10
    return [result, len(calls)]


def short_circuits(x: int) -> list[object]:
    calls: list[int] = []

    def last() -> int:
        calls.append(1)
        return x

    result = 5 < 3 < last()
    return [result, len(calls)]


def float_chain(a: float, b: float, c: float) -> bool:
    return a < b < c
