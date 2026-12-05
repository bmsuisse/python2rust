def fill(out: list[int], n: int) -> None:
    for i in range(n):
        out.append(i)


def use() -> list[int]:
    xs: list[int] = []
    fill(xs, 3)
    fill(xs, 2)
    return xs


def bump(d: dict[str, int]) -> None:
    d["n"] = d.get("n", 0) + 1


def forward(xs: list[int]) -> int:
    fill(xs, 1)
    return len(xs)


def reassign(s: str, n: int) -> str:
    s = s.strip()
    n -= 1
    return s + str(n)
