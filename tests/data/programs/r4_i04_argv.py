import sys


def main(argv: list[str]) -> int:
    print(len(argv) >= 1)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
