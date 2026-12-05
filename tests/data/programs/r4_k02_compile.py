from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Node:
    val: int
    children: list["Node"] = field(default_factory=list)


@dataclass
class Inv:
    stock: dict[str, int] = field(default_factory=dict)


def depth(n: Node) -> int:
    if not n.children:
        return 1
    return 1 + max(depth(c) for c in n.children)


def find(xs: list[int], t: int) -> Optional[int]:
    for i, x in enumerate(xs):
        if x == t:
            return i
    return None


def first_or(xs: list[str], d: str) -> str:
    return xs[0] if xs else d


def restock(inv: Inv, k: str, n: int) -> None:
    inv.stock[k] = inv.stock.get(k, 0) + n


def swap(a: int, b: int) -> tuple[int, int]:
    return b, a


def label(x: Optional[int]) -> str:
    if x is None:
        return "none"
    return "v" + str(x + 1)


def words(s: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for w in s.split(" "):
        out[w] = out.get(w, 0) + 1
    return out


def pairs(xs: list[int]) -> list[tuple[int, int]]:
    return [(a, b) for a in xs for b in xs if a < b]


def grow(xs: list[int]) -> list[int]:
    i = 0
    while i < len(xs):
        if xs[i] % 2 == 0:
            xs[i] = xs[i] // 2
        i += 1
    return xs


def total(inv: Inv) -> int:
    t = 0
    for k, v in inv.stock.items():
        t += v * len(k)
    return t


def nested(n: int) -> int:
    def helper(k: int) -> int:
        return k * n
    return helper(3)


def main() -> None:
    tree = Node(1, [Node(2, [Node(3)]), Node(4)])
    print(depth(tree))
    print(find([5, 6, 7], 6) == 1, find([1], 9) is None)
    print(first_or([], "d"), first_or(["a"], "d"))
    inv = Inv()
    restock(inv, "ab", 2)
    restock(inv, "ab", 3)
    print(inv.stock["ab"], total(inv))
    a, b = swap(1, 2)
    print(a, b)
    print(label(None), label(4))
    w = words("a b a")
    print(w["a"], len(w))
    print(len(pairs([1, 2, 3])))
    g = grow([2, 3, 4])
    print(g[0], g[2])
    print(nested(5))


if __name__ == "__main__":
    main()
