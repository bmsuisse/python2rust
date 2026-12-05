"""Trap: negative indexes count from the end, slices clamp instead of failing, and -0 is 0.

Rust indexing panics (or underflows an unsigned index), and `xs[-n:]` with n == 0 is the whole list.
"""


def last(xs: list[int]) -> int:
    return xs[-1]


def get(xs: list[int], i: int) -> int:
    return xs[i]


def slice_of(xs: list[int], start: int, stop: int) -> list[int]:
    return xs[start:stop]


def step_slice(xs: list[int], step: int) -> list[int]:
    return xs[::step]


def tail(xs: list[int], n: int) -> list[int]:
    return xs[-n:]


def head(xs: list[int], n: int) -> list[int]:
    return xs[:-n]


def rotate(xs: list[int], k: int) -> list[int]:
    return xs[-k:] + xs[:-k]


def str_slice(s: str, start: int, stop: int) -> str:
    return s[start:stop]


def pop_last(xs: list[int]) -> list[object]:
    v = xs.pop()
    return [v, xs]


def insert_at(xs: list[int], i: int, v: int) -> list[int]:
    xs.insert(i, v)
    return xs
