def head(s: str) -> str:
    return s[:3]


def tail(s: str) -> str:
    return s[1:]


def mid(s: str) -> str:
    return s[1:-1]


def last_two(s: str) -> str:
    return s[-2:]


def first(s: str) -> str:
    return s[0] + s[-1]


def reverse(s: str) -> str:
    return s[::-1]


def window(xs: list[int], i: int, n: int) -> list[int]:
    return xs[i : i + n]


def rest(xs: list[int]) -> list[int]:
    return xs[1:]


def flip(xs: list[int]) -> list[int]:
    return xs[::-1]


def pair(t: tuple[int, str]) -> str:
    return t[1] + str(t[0])
