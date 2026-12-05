from dataclasses import dataclass, field


@dataclass
class Inv:
    stock: dict[str, int] = field(default_factory=dict)
    log: list[str] = field(default_factory=list)


def restock(inv: Inv, k: str, n: int) -> None:
    inv.stock[k] = inv.stock.get(k, 0) + n


def note(inv: Inv, s: str) -> None:
    inv.log.append(s)


def main() -> None:
    inv = Inv()
    restock(inv, "ab", 2)
    note(inv, "x")
    print(len(inv.stock), len(inv.log))


if __name__ == "__main__":
    main()
