def compute() -> int:
    return BASE * 2


BASE = 10
DOUBLE = compute()
NAMES = ["a", "b"]
COUNT = len(NAMES)
print("import", DOUBLE, COUNT)


def main() -> None:
    print(DOUBLE, COUNT, BASE)


if __name__ == "__main__":
    main()
