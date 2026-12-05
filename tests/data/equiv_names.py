def rnd2(x: float) -> int:
    return round(x)


def divmod_(a: int, b: int) -> tuple[int, int]:
    return (a // b, a % b)


def _helper(x: int) -> int:
    return x + 1


def match(x: int) -> int:
    return _helper(x)


def toTitle(s: str) -> str:
    return s.upper()
