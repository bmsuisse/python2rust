"""Trap: Python raises where Rust returns a value (inf, NaN, -1) or panics with a different message.

Each function documents one operation whose failure mode is part of the contract.
"""

import math


def int_div(a: int, b: int) -> int:
    return a // b


def float_div(a: float, b: float) -> float:
    return a / b


def int_modulo(a: int, b: int) -> int:
    return a % b


def parse_int(s: str) -> int:
    return int(s)


def lookup(d: dict[str, int], key: str) -> int:
    return d[key]


def element(xs: list[int], i: int) -> int:
    return xs[i]


def square_root(x: float) -> float:
    return math.sqrt(x)


def natural_log(x: float) -> float:
    return math.log(x)


def float_to_int(s: str) -> int:
    return int(float(s))


def find_index(s: str, sub: str) -> int:
    return s.index(sub)


def find_or_minus_one(s: str, sub: str) -> int:
    return s.find(sub)


def remove_first(xs: list[int], v: int) -> list[int]:
    xs.remove(v)
    return xs


def zero_to_negative_power(base: int, exp: int) -> float:
    return base**exp


def big_float_power(x: float, n: int) -> float:
    return x**n


def first_of(xs: list[int]) -> int:
    return next(iter(xs))


def divmod_checked(a: int, b: int) -> tuple[int, int]:
    return divmod(a, b)
