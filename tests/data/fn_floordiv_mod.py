def halves(a: int) -> int:
    return a // 2


def wrap(a: int, n: int) -> int:
    return a % n


def count_pages(items: list[int], size: int) -> int:
    return (len(items) + size - 1) // size


def positive_half(items: list[int]) -> int:
    return len(items) // 2


def fdiv(a: float, b: float) -> float:
    return a // b + a % b
