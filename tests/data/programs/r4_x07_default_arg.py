def f(x: int, acc: list[int] = []) -> list[int]:
    acc.append(x)
    return acc


def main() -> None:
    print(f(1))
    print(f(2))


if __name__ == "__main__":
    main()
