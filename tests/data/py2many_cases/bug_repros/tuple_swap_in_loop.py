"""Tuple assignment to existing variables inside a loop.

py2many 0.9 emits `let (a, b) = (b, a + b);` for every tuple assignment, so inside
a loop it shadows the outer variables and fib() returns 0 for every n while the
generated Rust compiles. Original input written for python2rust.
"""


def fib(n: int) -> int:
    a, b = 0, 1
    i = 0
    while i < n:
        a, b = b, a + b
        i += 1
    return a


def main() -> None:
    assert fib(0) == 0
    assert fib(1) == 1
    assert fib(10) == 55
    print("ok")


if __name__ == "__main__":
    main()
