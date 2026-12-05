import functools


@functools.cache
def slow(n: int) -> int:
    return n * 2


def fine(n: int) -> int:
    return n
