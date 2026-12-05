"""Trap: lists and dicts are shared references; default arguments are evaluated once.

Translations that clone on assignment (or give each call a fresh default) change the observable result.
"""


def shared_default(a: int, b: int) -> list[int]:
    def push(v: int, acc: list[int] = []) -> list[int]:  # noqa: B006
        acc.append(v)
        return acc

    push(a)
    return push(b)


def alias_mutation(xs: list[int]) -> list[int]:
    ys = xs
    ys.append(99)
    return xs


def copy_is_independent(xs: list[int]) -> list[list[int]]:
    ys = xs[:]
    ys.append(99)
    return [xs, ys]


def repeated_rows(n: int) -> list[list[int]]:
    grid = [[0] * n] * 2
    grid[0][0] = 1
    return grid


def separate_rows(n: int) -> list[list[int]]:
    grid = [[0] * n for _ in range(2)]
    grid[0][0] = 1
    return grid


def extend_with_self(xs: list[int]) -> list[int]:
    xs.extend(xs)
    return xs


def late_binding(n: int) -> list[int]:
    fs = [lambda: i for i in range(n)]  # noqa: B023
    return [f() for f in fs]


def loop_variable_leaks(n: int) -> int:
    for i in range(n):  # noqa: B007
        pass
    return i  # type: ignore[possibly-undefined]


def nested_dict_alias(keys: list[str]) -> dict[str, list[int]]:
    shared: list[int] = []
    d = {k: shared for k in keys}
    for i, k in enumerate(keys):
        d[k].append(i)
    return d
