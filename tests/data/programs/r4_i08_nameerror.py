def compute() -> int:
    return LATER + 1


print("start")
X = compute()
LATER = 41


def main() -> None:
    print(X)


if __name__ == "__main__":
    main()
