class A:
    def __init__(self) -> None:
        self.xs: list[int] = []


class B:
    def __init__(self, a: A) -> None:
        self.a = a


def main() -> None:
    a = A()
    b = B(a)
    a.xs.append(1)
    b.a.xs.append(2)
    print(a.xs, b.a.xs)
    c = b.a
    c.xs.append(3)
    print(a.xs)


if __name__ == "__main__":
    main()
