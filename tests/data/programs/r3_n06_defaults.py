def f(a: int, b: int = 2, *, c: str = "c") -> str:
    return f"{a}{b}{c}"


def g(xs: list[int] = []) -> int:
    xs.append(1)
    return len(xs)


def main() -> None:
    print(f(1), f(1, 3), f(1, c="z"), f(b=5, a=0))
    print(g(), g(), g([9]))


main()
