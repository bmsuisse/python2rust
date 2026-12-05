class Bag:
    def __init__(self) -> None:
        self.items: list[int] = []

    def get(self) -> list[int]:
        return self.items


def main() -> None:
    b = Bag()
    xs = b.get()
    xs.append(3)
    print(b.items)


if __name__ == "__main__":
    main()
