"""Chained comparisons, keyword arguments and default values.

py2many 0.9: `1 < a < 10` keeps only `1 < a`; `f(b=2, a=1)` is emitted as `f()`
(all arguments dropped); the default `b: int = 3` is dropped from the signature.
Original input written for python2rust.
"""


def in_range(a: int) -> bool:
    return 1 < a < 10


def add(a: int, b: int = 3) -> int:
    return a + b


def main() -> None:
    assert in_range(5)
    assert not in_range(10)
    assert not in_range(1)
    assert add(1) == 4
    assert add(b=2, a=1) == 3
    assert add(1, 5) == 6
    print("ok")


if __name__ == "__main__":
    main()
