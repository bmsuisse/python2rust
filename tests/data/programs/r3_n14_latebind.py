from typing import Callable


def make() -> int:
    fs: list[Callable[[], int]] = []
    for i in range(3):
        fs.append(lambda: i)
    return fs[0]() + fs[1]() * 10


def make2() -> int:
    fs: list[Callable[[], int]] = [lambda: i for i in range(3)]
    return fs[0]() + fs[1]() * 10


def make3() -> Callable[[int], int]:
    k = 1
    f = lambda x: x + k
    return f


def scope() -> int:
    x = 5
    ys = [x for x in range(3)]
    return x + len(ys)


def main() -> None:
    print(make())
    print(make2())
    print(make3()(1))
    print(scope())


main()
