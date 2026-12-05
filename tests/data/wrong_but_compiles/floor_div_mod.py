"""Trap: // floors and % takes the sign of the divisor; Rust's / and % truncate toward zero.

Division by zero raises for floats too, where Rust yields inf or NaN.
"""


def floor_div(a: int, b: int) -> int:
    return a // b


def modulo(a: int, b: int) -> int:
    return a % b


def divmod_pair(a: int, b: int) -> tuple[int, int]:
    return divmod(a, b)


def float_floor_div(a: float, b: float) -> float:
    return a // b


def float_modulo(a: float, b: float) -> float:
    return a % b


def true_div(a: int, b: int) -> float:
    return a / b


def wrap_hour(h: int) -> int:
    return (h - 1) % 12 + 1


def truncate(x: float) -> int:
    return int(x)


def pow_mod(base: int, exp: int, mod: int) -> int:
    return pow(base, exp, mod)


def int_pow(base: int, exp: int) -> float | int:
    return base**exp
