from dataclasses import dataclass


@dataclass
class Acc:
    total: int = 0


def bump(accs: list[Acc]) -> int:
    for a in accs:
        a.total += 5
    return accs[0].total + accs[1].total


def grid_rows(rows: list[list[int]]) -> int:
    for row in rows:
        row.append(0)
    return sum(len(r) for r in rows)


def values(d: dict[str, Acc]) -> int:
    for v in d.values():
        v.total = 9
    return d["a"].total


def groups(xs: list[int]) -> int:
    out: list[list[int]] = []
    cur: list[int] = []
    for x in xs:
        cur.append(x)
        if x % 3 == 0:
            out.append(cur)
            cur = []
    out.append(cur)
    return len(out) * 10 + len(out[0])


def fill_first() -> int:
    out: list[list[int]] = []
    for i in range(3):
        row: list[int] = []
        row.append(i)
        out.append(row)
    return len(out)


def main() -> None:
    print(bump([Acc(), Acc(1)]))
    print(grid_rows([[1], [2, 3]]))
    print(values({"a": Acc()}))
    print(groups([1, 2, 3, 4, 5]))
    print(fill_first())


main()
