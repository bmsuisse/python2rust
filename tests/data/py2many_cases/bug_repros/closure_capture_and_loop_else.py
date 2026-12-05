"""Nested functions that capture variables, and loop-else.

py2many 0.9 lifts a nested def to a Rust `fn` inside the function body, which cannot
capture `cnt`; `global n` becomes a comment. For while/else it emits a second
`let mut has_break` inside the loop, so the flag set by `break` is a different
variable and the else block runs anyway. Original input written for python2rust.
"""

TOTAL = 0


def outer() -> int:
    cnt = 10

    def inner(x: int) -> int:
        return x + cnt

    return inner(1) + cnt


def bump() -> int:
    global TOTAL
    TOTAL += 1
    return TOTAL


def search(xs: list[int], target: int) -> bool:
    found = False
    for x in xs:
        if x == target:
            found = True
            break
    else:
        return False
    return found


def while_else() -> int:
    n = 0
    while True:
        n += 1
        if n == 3:
            break
    else:
        n = -1
    return n


def main() -> None:
    assert outer() == 21
    assert bump() == 1 and bump() == 2
    assert search([1, 2, 3], 2)
    assert not search([1, 2, 3], 9)
    assert while_else() == 3
    print("ok")


if __name__ == "__main__":
    main()
