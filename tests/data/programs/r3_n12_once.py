def get() -> list[int]:
    return CACHE


CACHE: list[int] = [1, 2]


def main() -> None:
    print(len(get()))


if __name__ == "__main__":
    main()
