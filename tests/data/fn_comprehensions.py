def squares(n: int) -> list[int]:
    return [i * i for i in range(n)]


def odd_squares(xs: list[int]) -> list[int]:
    return [x * x for x in xs if x % 2 == 1 and x > 0]


def names(rows: dict[str, int]) -> list[str]:
    return [k for k, v in rows.items() if v > 1]


def lengths(words: list[str]) -> dict[str, int]:
    return {w: len(w) for w in words}


def invert(d: dict[str, int]) -> dict[int, str]:
    return {v: k for k, v in d.items()}


def lens(words: list[str]) -> set[int]:
    return {len(w) for w in words}


def grid(n: int) -> list[tuple[int, int]]:
    return [(i, j) for i in range(n) for j in range(n) if i != j]


def anyneg(xs: list[int]) -> bool:
    return any(x < 0 for x in xs) and all(x < 100 for x in xs)


def total(xs: list[int]) -> int:
    return sum(x * 2 for x in xs) + sum(xs) + max(xs) + min(xs)


def biggest(xs: list[int]) -> int:
    return max(xs, default=0) + max(1, 2) + min(3, 4, 5)


def totals(xs: list[float]) -> float:
    return sum(xs, 0.5)
