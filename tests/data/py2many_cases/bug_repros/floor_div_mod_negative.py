"""Floor division and modulo with negative operands.

py2many 0.9 maps // to Rust `/` and % to Rust `%`, which truncate toward zero and
give the remainder the dividend's sign. Python floors and gives the remainder the
divisor's sign. Original input written for python2rust; not part of py2many.
"""


def floordiv(a: int, b: int) -> int:
    return a // b


def mod(a: int, b: int) -> int:
    return a % b


def main() -> None:
    assert floordiv(-7, 2) == -4
    assert floordiv(7, -2) == -4
    assert floordiv(-7, -2) == 3
    assert mod(-7, 2) == 1
    assert mod(7, -2) == -1
    assert mod(-7, -2) == -1
    assert floordiv(1, 3) * 3 + mod(1, 3) == 1
    print("ok")


if __name__ == "__main__":
    main()
