"""Trap: round() is banker's rounding on the exact binary value, and returns an int without ndigits.

Rust's f64::round rounds half away from zero and always returns a float.
"""


def rnd(x: float) -> int:
    return round(x)


def rnd_digits(x: float, ndigits: int) -> float:
    return round(x, ndigits)


def rnd_int_digits(n: int, ndigits: int) -> int:
    return round(n, ndigits)


def rnd_zero_digits(x: float) -> float:
    return round(x, 0)


def fmt_fixed(x: float, ndigits: int) -> str:
    return f"{x:.{ndigits}f}"


def add_half_and_truncate(x: float) -> int:
    return int(x + 0.5)


def result_type(x: float) -> str:
    return type(round(x)).__name__


def digits_type(x: float) -> str:
    return type(round(x, 1)).__name__


def sum_rounded(xs: list[float]) -> int:
    return sum(round(x) for x in xs)
