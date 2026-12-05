from dataclasses import dataclass, field


@dataclass
class Row:
    v: int


@dataclass
class Bag:
    items: list[int] = field(default_factory=list)


def get_items(b: Bag) -> list[int]:
    return b.items


def ident(r: Row) -> Row:
    return r


def reg(d: dict[str, Row], k: str, r: Row) -> None:
    d[k] = r


def ext(rows: list[Row], r: Row) -> None:
    rows.extend([r])


def bump(r: Row) -> None:
    r.v += 1


def f1() -> None:
    b = Bag()
    xs = get_items(b)
    xs.append(3)
    print(len(b.items))


def f2() -> None:
    r = Row(1)
    s = ident(r)
    s.v = 2
    print(r.v)


def f3() -> None:
    d: dict[str, Row] = {}
    r = Row(1)
    reg(d, "a", r)
    r.v = 3
    print(d["a"].v)


def f4() -> None:
    rows: list[Row] = []
    r = Row(1)
    ext(rows, r)
    r.v = 4
    print(rows[0].v)


def f5() -> None:
    r = Row(1)
    bump(r)
    print(r.v)


def f6() -> None:
    d: dict[str, list[int]] = {}
    lst = d.setdefault("a", [])
    lst.append(1)
    print(len(d["a"]))


def f7() -> None:
    a = b = [0]
    a.append(1)
    print(len(b))


def f8() -> None:
    rows: list[Row] = []
    r = Row(1)
    rows += [r]
    r.v = 8
    print(rows[0].v)


def f9() -> None:
    r = Row(1)
    rows = [r]
    r.v = 9
    print(rows[0].v)


def main() -> None:
    f1()
    f2()
    f3()
    f4()
    f5()
    f6()
    f7()
    f8()
    f9()


if __name__ == "__main__":
    main()
