from dataclasses import dataclass, field

from pydantic import BaseModel, ConfigDict


class Inner(BaseModel):
    model_config = ConfigDict(frozen=True)
    x: int = 0


class Outer(BaseModel):
    inner: Inner = Inner()
    n: int = 0


@dataclass(frozen=True)
class Pt:
    a: int
    b: int = 2


@dataclass
class Bag:
    items: list[str] = field(default_factory=list)


def main() -> None:
    o = Outer()
    o.n = 5
    print(o.n)
    try:
        o.inner.x = 3
        print("mutated", o.inner.x)
    except Exception:
        print("frozen")
    p = Pt(1)
    print(p.a + p.b)
    bag = Bag()
    bag.items.append("q")
    bag2 = Bag()
    print(len(bag.items), len(bag2.items))
    q = p
    print(q.a)


main()
