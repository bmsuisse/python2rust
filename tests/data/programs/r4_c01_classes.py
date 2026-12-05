from dataclasses import dataclass, field


class Base:
    def __init__(self, n: int) -> None:
        self.n = n

    def name(self) -> str:
        return "base"

    def describe(self) -> str:
        return self.name() + str(self.n)


class Child(Base):
    def name(self) -> str:
        return "child"


@dataclass
class Pt:
    x: int
    y: int = 0
    tags: list[str] = field(default_factory=list)


class Counter:
    total: int = 0

    def __init__(self) -> None:
        Counter.total += 1


def show(b: Base) -> str:
    return b.describe()


def main() -> None:
    print(Child(3).describe())
    print(show(Child(4)))
    items: list[Base] = [Base(1), Child(2)]
    for it in items:
        print(it.name())
    p = Pt(1)
    q = Pt(1)
    print(p == q, p)
    p.tags.append("a")
    print(q.tags, p == q)
    Counter()
    Counter()
    print(Counter.total)
    r = p
    r.x = 50
    print(p.x)


if __name__ == "__main__":
    main()
