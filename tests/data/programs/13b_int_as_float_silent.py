def show(x: float) -> str:
    return f"{x}"


def total(prices: list[float]) -> float:
    t: float = 0
    for p in prices:
        t += p
    return t


def main() -> None:
    y: float = 3
    print(y, show(2), total([]))


main()
