"""Trap: Python ints never overflow, and bitwise operators act on infinite two's complement.

A direct translation to i64 wraps (release) or panics (debug) once a value passes 2**63 - 1.
"""


def factorial(n: int) -> int:
    out = 1
    for i in range(2, n + 1):
        out *= i
    return out


def power_of_two(n: int) -> int:
    return 2**n


def multiply(a: int, b: int) -> int:
    return a * b


def add(a: int, b: int) -> int:
    return a + b


def negate_abs(a: int) -> int:
    return abs(-a)


def sum_of_squares(n: int) -> int:
    return sum(i * i for i in range(n + 1))


def poly_hash(s: str) -> int:
    h = 7
    for ch in s:
        h = h * 31 + ord(ch)
    return h


def mask32(x: int) -> int:
    return x & 0xFFFFFFFF


def shift_right(x: int, n: int) -> int:
    return x >> n


def shift_left(x: int, n: int) -> int:
    return x << n


def parse_big(s: str) -> int:
    return int(s) + 1
