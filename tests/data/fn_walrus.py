def first_pos(xs: list[int]) -> int:
    if (n := len(xs)) > 0:
        return n
    return -1


def drain(xs: list[int]) -> int:
    total = 0
    while (n := len(xs)) > 3:
        xs.pop()
        total += n
    return total


def twice(s: str) -> int:
    if (a := len(s)) > 2 and a < 10:
        return a
    return 0
