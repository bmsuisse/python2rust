TABLE: dict[str, int] = {"a": 1}
DERIVED = {k: v * 2 for k, v in TABLE.items()}


def lookup(k: str) -> int:
    return DERIVED.get(k, 0)


def main() -> None:
    print(lookup("a"), lookup("z"))


if __name__ == "__main__":
    main()
