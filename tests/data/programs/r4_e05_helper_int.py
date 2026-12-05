def parse(s: str) -> int:
    return int(s)


def safe(s: str) -> int:
    try:
        return parse(s)
    except ValueError:
        return -1


def total(xs: list[str]) -> int:
    return sum(safe(x) for x in xs)


def main() -> None:
    print(total(["1", "x", "3"]))
    print([safe(x) for x in ["4", "y"]])


if __name__ == "__main__":
    main()
