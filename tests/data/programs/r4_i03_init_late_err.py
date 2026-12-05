def compute() -> int:
    return LATER + 1


try:
    X = compute()
except NameError:
    X = -1
LATER = 41


def main() -> None:
    print(X)


if __name__ == "__main__":
    main()
