"""Trap: tuple assignment evaluates the whole right-hand side before assigning anything.

A line-by-line translation (`a = b; b = a + b`) compiles and silently computes something else.
"""


def fib(n: int) -> int:
    a, b = 0, 1
    for _ in range(n):
        a, b = b, a + b
    return a


def swap_pair(a: int, b: int) -> tuple[int, int]:
    a, b = b, a
    return a, b


def rotate3(a: int, b: int, c: int) -> tuple[int, int, int]:
    a, b, c = b, c, a
    return a, b, c


def gcd(a: int, b: int) -> int:
    while b:
        a, b = b, a % b
    return a


def swap_in_list(xs: list[int], i: int, j: int) -> list[int]:
    xs[i], xs[j] = xs[j], xs[i]
    return xs


def index_then_store(xs: list[int]) -> list[int]:
    # The right-hand side is (1, 5); targets are then assigned left to right, so `i` is already 1
    # when `xs[i]` is stored: the element at index 1 changes, not the one at index 0.
    i = 0
    i, xs[i] = 1, 5
    return xs
