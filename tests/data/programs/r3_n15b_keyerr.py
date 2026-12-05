def get(d: dict[str, int], k: str) -> int:
    return d[k]


def main() -> None:
    d: dict[str, int] = {"a": 1}
    try:
        print(get(d, "b"))
    except KeyError:
        print("no key")
    print("done")


main()
