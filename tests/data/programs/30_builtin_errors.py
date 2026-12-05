def get(d: dict[str, int], k: str) -> int:
    return d[k]


def idx(xs: list[int], i: int) -> int:
    return xs[i]


def ratio(a: int, b: int) -> int:
    return a // b


def parse(s: str) -> int:
    return int(s)


def chain(d: dict[str, int], k: str) -> int:
    return get(d, k) + 1


def swallow_other(d: dict[str, int], k: str) -> str:
    try:
        return str(chain(d, k))
    except ValueError:
        return "value"


def uncaught_class() -> int:
    try:
        return 1
    except KeyError:
        return 2


def main() -> None:
    d = {"a": 1}
    for k in ["a", "b"]:
        try:
            print(chain(d, k))
        except KeyError as e:
            print("no key", e)
    try:
        print(idx([1], 5))
    except IndexError as e:
        print("no idx", e)
    try:
        print(ratio(1, 0))
    except ZeroDivisionError as e:
        print("zero", e)
    try:
        print(parse("x1"))
    except ValueError as e:
        print("bad int", e)
    try:
        print(swallow_other(d, "zz"))
    except LookupError:
        print("lookup")
    print(uncaught_class())
    print("done")


main()
