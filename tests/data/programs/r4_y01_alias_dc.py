from dataclasses import dataclass, field


@dataclass
class Row:
    v: int


@dataclass
class Bag:
    items: list[int] = field(default_factory=list)


@dataclass
class Holder:
    row: Row


def add(rows: list[Row], r: Row) -> None:
    rows.append(r)


def get_items(b: Bag) -> list[int]:
    return b.items


def callee_store() -> None:
    rows: list[Row] = []
    r = Row(1)
    add(rows, r)
    r.v = 99
    print(rows[0].v)


def return_field() -> None:
    b = Bag()
    xs = get_items(b)
    xs.append(3)
    print(b.items)


def holder() -> None:
    r = Row(1)
    h = Holder(r)
    r.v = 5
    print(h.row.v)
    h.row.v = 7
    print(r.v)


def from_list() -> None:
    rows = [Row(1), Row(2)]
    first = rows[0]
    first.v = 100
    print(rows[0].v)
    for r in rows:
        r.v += 1
    print([r.v for r in rows])
    m = {"a": Row(3)}
    m["a"].v = 9
    x = m["a"]
    x.v = 10
    print(m["a"].v)


def tuple_alias() -> None:
    r = Row(1)
    pair = (r, 2)
    r.v = 8
    print(pair[0].v)
    a, b = r, r
    a.v = 11
    print(b.v, r.v)


def nested_lists() -> None:
    grid = [[0, 0], [0, 0]]
    row = grid[0]
    row[1] = 5
    print(grid)
    d: dict[str, list[int]] = {"k": [1]}
    d["k"].append(2)
    print(d)
    lst = d["k"]
    lst.append(3)
    print(d)


def main() -> None:
    callee_store()
    return_field()
    holder()
    from_list()
    tuple_alias()
    nested_lists()


if __name__ == "__main__":
    main()
