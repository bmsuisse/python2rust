class Acc:
    def __init__(self, total: int) -> None:
        self.total = total


def main() -> None:
    accs = [Acc(1), Acc(2)]
    first = accs[0]
    first.total = 100
    print(accs[0].total)
    snapshot = list(accs)
    snapshot[1].total = 50
    print(accs[1].total)
    by = {"a": accs[0]}
    by["a"].total = 7
    print(accs[0].total)


if __name__ == "__main__":
    main()
