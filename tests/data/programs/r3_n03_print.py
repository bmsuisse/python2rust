def show() -> None:
    print(True, False, None)
    print(1, 2.0, "s", sep="-")
    print("a", end="")
    print("b")
    print(10 / 4, 10 // 4, 7 % -3, -7 // 2, 1e16, 1e-5, 0.1 + 0.2, 100.0, 1 / 3)
    print(int(3.9), int(-3.9), round(2.5), round(3.5), round(-2.5), float(3))
    print(abs(-3), abs(-2.5), max(3, 7), min(2.5, 1.0), True + True, 3 * True)
    print(str(True), str(1.0), str(10**18), repr("x"))
    print(bool(0), bool(""), bool("a"), bool(0.0), not 3)


def main() -> None:
    show()


main()
