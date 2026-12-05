"""Which variables need `let mut` / `&mut`.

py2many 0.9 counts assignments per name and only treats `.append` as a mutating
call. Parameters that are re-assigned once, list parameters written through
xs[i] = v, `.sort()`/`.extend()` receivers and variables assigned once in each
branch of an if/else all come out wrong. Original input written for python2rust.
"""


def countdown(n: int) -> int:
    steps = 0
    while n > 0:
        n -= 1
        steps += 1
    return steps


def set_first(xs: list[int]) -> int:
    xs[0] = 5
    return xs[0]


def sorted_head() -> int:
    ys = [3, 1, 2]
    ys.sort()
    zs = [1]
    zs.extend([2])
    return ys[0] + zs[1]


def pick(flag: bool) -> int:
    if flag:
        v = 1
    else:
        v = 2
    return v


def main() -> None:
    assert countdown(3) == 3
    data = [1, 2]
    assert set_first(data) == 5 and data[0] == 5
    assert sorted_head() == 3
    assert pick(True) == 1 and pick(False) == 2
    print("ok")


if __name__ == "__main__":
    main()
