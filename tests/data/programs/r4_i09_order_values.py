def make() -> list[int]:
    return [BASE, BASE * 2]


BASE = 3
VALS = make()
BASE2 = VALS[1] + 1
TOTAL = sum(VALS) + BASE2


def main() -> None:
    print(VALS[0], BASE2, TOTAL)


if __name__ == "__main__":
    main()
