def load(n: int) -> int:
    print("loading", n)
    return n * 2


A: int = load(1)
print("between")
B: int = load(2)


def main() -> None:
    print("main", B)


main()
