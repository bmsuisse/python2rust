def get_all(d: dict[str, int], ks: list[str]) -> int:
    try:
        xs = [d[k] for k in ks]
        return len(xs)
    except KeyError:
        return -1


def div_all(xs: list[int]) -> int:
    try:
        ys = [10 // x for x in xs]
        return sum(ys)
    except ZeroDivisionError:
        return -2


def parse_all(xs: list[str]) -> int:
    try:
        return sum(int(x) for x in xs)
    except ValueError:
        return -3


def main() -> None:
    print(get_all({"a": 1}, ["a", "b"]))
    print(div_all([1, 0]))
    print(parse_all(["1", "z"]))
    print("done")


if __name__ == "__main__":
    main()
