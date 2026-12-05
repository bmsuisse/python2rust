def make(n: int) -> list[int]:
    out: list[int] = []
    fs = [lambda: i for i in range(n)]
    for f in fs:
        out.append(f())
    return out


def adders() -> list[int]:
    res: list[int] = []
    k = 10
    add = lambda x: x + k
    k = 20
    res.append(add(1))
    return res


def scope() -> int:
    x = 5
    ys = [x for x in range(3)]
    return x + len(ys)


def main() -> None:
    print(make(3))
    print(adders())
    print(scope())


main()
