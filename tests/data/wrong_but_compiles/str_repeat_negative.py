"""Trap: sequence multiplication with a count <= 0 gives an empty sequence, never an error.

Rust's str::repeat takes an unsigned count, so a negative count cannot even be written down.
"""


def repeat(s: str, n: int) -> str:
    return s * n


def repeat_list(xs: list[int], n: int) -> list[int]:
    return xs * n


def pad_left(s: str, width: int) -> str:
    return " " * (width - len(s)) + s


def underline(title: str, extra: int) -> str:
    return title + "\n" + "=" * (len(title) + extra)


def banner(s: str, n: int) -> str:
    return (s + "-") * n


def zeros(n: int) -> list[int]:
    return [0] * n
