NAMES: list[str] = ["a"]
NAMES.append("b")
LIMIT: int = 10
print("loading")


def count() -> int:
    return len(NAMES)


def lim() -> int:
    return LIMIT


print("count at import", count())
LIMIT = 20


def main() -> None:
    print(count(), lim())


main()
