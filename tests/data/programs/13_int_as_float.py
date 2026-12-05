def show(x: float) -> str:
    return f"{x}"


def half(n: int) -> float:
    if n == 0:
        return 0
    return n / 2


def main() -> None:
    y: float = 3
    print(y)
    print(show(2))
    print(half(0), half(3))
    zs: list[float] = [1, 2]
    print(zs[0] + zs[1])
    print(max(1, 2.5), max(3, 2.5))
    print(sum([1, 2]) / 1)


main()
