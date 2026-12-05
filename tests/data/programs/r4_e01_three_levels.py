def c(x: str) -> int:
    return int(x)


def b(x: str) -> int:
    return c(x) + 1


def a(x: str) -> int:
    return b(x) * 2


def main() -> None:
    for s in ["3", "x"]:
        try:
            print(a(s))
        except ValueError as e:
            print("VE", e)
        finally:
            print("fin", s)


if __name__ == "__main__":
    main()
