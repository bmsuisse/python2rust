def swap(a: int, b: int) -> tuple[int, int]:
    a, b = b, a
    return a, b


def divmod2(a: int, b: int) -> tuple[int, int]:
    q, r = a // b, a % b
    return q, r


def first_pair(pairs: list[tuple[int, str]]) -> str:
    for n, s in pairs:
        if n > 0:
            return s
    return ""


def triple() -> int:
    x = y = 0
    x += 1
    return x + y
