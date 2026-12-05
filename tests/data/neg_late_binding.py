from typing import Callable


def closures() -> list[int]:
    fs: list[Callable[[], int]] = []
    for i in range(3):
        fs.append(lambda: i)
    return [f() for f in fs]


def adder(n: int) -> Callable[[int], int]:
    return lambda x: x + n


def keyed(xs: list[str], k: int) -> list[str]:
    return sorted(xs, key=lambda s: len(s) + k)
