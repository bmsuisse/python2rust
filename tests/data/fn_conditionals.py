def sign(n: int) -> str:
    if n > 0:
        return "positive"
    elif n < 0:
        return "negative"
    else:
        return "zero"


def clamp(x: int, lo: int, hi: int) -> int:
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def label(n: int) -> str:
    return "big" if n > 100 else "small"


def both(a: bool, b: bool) -> bool:
    return a and b or not a


def in_range(n: int) -> bool:
    return 0 <= n < 10 and n not in (3, 4)


def known(color: str) -> bool:
    return color in ("red", "green", "blue")
