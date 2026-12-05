def zeros(x: float) -> str:
    a = abs(-0.0)
    b = abs(x)
    c = -0.0
    d = (-0.0) ** 2
    e = round(-0.4)
    return f"{a} {b} {c} {d} {e} {-x} {abs(-x)}"


def main() -> None:
    print(zeros(0.0))
    print(zeros(-0.0))


main()
