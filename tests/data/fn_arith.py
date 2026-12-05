def add(a: int, b: int) -> int:
    return a + b


def mixed(a: int, b: float) -> float:
    return a * b + 1


def divide(a: int, b: int) -> float:
    return a / b


def power(a: int) -> int:
    return a ** 2 + 2 ** 3


def negate(x: int) -> int:
    return -x


def bits(a: int, b: int) -> int:
    return (a & b) | (a ^ b) << 1


def compare_chain(a: int, b: int, c: int) -> bool:
    return a < b < c


def magnitude(x: float) -> float:
    return abs(x) + round(x) + int(x)
