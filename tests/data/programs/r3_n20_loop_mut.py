from dataclasses import dataclass


@dataclass
class Acc:
    total: int = 0


def bump_all(accs: list[Acc]) -> int:
    for a in accs:
        a.total += 5
    return accs[0].total + accs[1].total


def main() -> None:
    print(bump_all([Acc(), Acc(1)]))


main()
