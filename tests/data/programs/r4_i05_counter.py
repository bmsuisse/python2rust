CALLS: list[int] = []
print("init")


def main() -> None:
    CALLS.append(1)
    print(len(CALLS))


if __name__ == "__main__":
    main()
