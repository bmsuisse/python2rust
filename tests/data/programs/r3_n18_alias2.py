from pydantic import BaseModel


class M(BaseModel):
    n: int = 0


def grid() -> int:
    rows: list[list[int]] = []
    row: list[int] = []
    rows.append(row)
    row.append(1)
    return len(rows[0])


def models() -> int:
    ms: list[M] = []
    m = M()
    ms.append(m)
    m.n = 7
    return ms[0].n


def dicts() -> int:
    d: dict[str, list[int]] = {}
    v: list[int] = []
    d["a"] = v
    v.append(3)
    return len(d["a"])


def loopmut() -> int:
    ms: list[M] = [M(), M()]
    for m in ms:
        m.n = 4
    return ms[0].n + ms[1].n


def main() -> None:
    print(grid(), models(), dicts(), loopmut())


main()
