"""Trap: str(float) is the shortest repr that round-trips, with Python's own exponent rules.

Rust prints 1e16 as 10000000000000000, 100.0 as 100 and never writes a "+" in an exponent.
"""


def to_str(x: float) -> str:
    return str(x)


def add_to_str(a: float, b: float) -> str:
    return str(a + b)


def interpolate(x: float) -> str:
    return f"value={x}"


def from_text(s: str) -> str:
    return str(float(s))


def int_as_float(n: int) -> str:
    return str(float(n))


def format_general(x: float) -> str:
    return f"{x:g}"


def format_precision(x: float) -> str:
    return f"{x:.3}"


def format_exp(x: float) -> str:
    return f"{x:e}"


def is_whole(x: float) -> bool:
    return x.is_integer()


def sum_equals(a: float, b: float, c: float) -> bool:
    return a + b == c


def repr_list(xs: list[float]) -> str:
    return str(xs)
