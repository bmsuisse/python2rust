def get(d: dict[str, int], k: str) -> int:
    return d[k]


def idx(xs: list[int], i: int) -> int:
    return xs[i]


def main() -> None:
    d: dict[str, int] = {"a": 1}
    try:
        print(get(d, "b"))
    except KeyError:
        print("no key")
    try:
        print(idx([1], 5))
    except IndexError:
        print("no idx")
    try:
        print(int("x1"))
    except ValueError:
        print("bad int")
    print("done")


main()
