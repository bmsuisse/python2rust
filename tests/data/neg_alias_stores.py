from dataclasses import dataclass


@dataclass
class M:
    n: int = 0


def append_then_mutate() -> int:
    rows: list[list[int]] = []
    row: list[int] = []
    rows.append(row)
    row.append(1)
    return len(rows[0])


def model_then_mutate() -> int:
    ms: list[M] = []
    m = M()
    ms.append(m)
    m.n = 7
    return ms[0].n


def dict_value_then_mutate() -> int:
    d: dict[str, list[int]] = {}
    v: list[int] = []
    d["a"] = v
    v.append(3)
    return len(d["a"])


def mutate_through_container() -> int:
    d: dict[str, list[int]] = {}
    v: list[int] = []
    d["a"] = v
    d["a"].append(3)
    return len(v)


def second_name() -> int:
    a: list[int] = [1]
    b = a
    b.append(2)
    return len(a)


def literal_twice() -> int:
    row: list[int] = []
    pair = [row, row]
    row.append(1)
    return len(pair[0])


def closure_capture() -> int:
    xs: list[int] = []
    f = lambda: len(xs)
    xs.append(1)
    return f()


def loop_var_over_param(items: list[list[int]]) -> int:
    for it in items:
        it.append(1)
    return len(items[0])


def untouched_after_store() -> int:
    rows: list[list[int]] = []
    row: list[int] = []
    row.append(1)
    rows.append(row)
    return len(rows[0])
