"""Regressions found by porting trials: outputs that compiled but were wrong."""

import json
from collections.abc import Callable


def cell(value: object) -> str:
    if value is None:
        return "NULL"
    return "other"


def present(value: object) -> bool:
    return value is not None


def eq_none(value: object) -> bool:
    return value == None  # noqa: E711


def optional_object(value: object | None) -> list[bool]:
    return [value is None, value is not None]


def last_seen(xs: list[int]) -> int:
    x = 0
    for x in xs:
        pass
    return x


def last_pair(pairs: list[tuple[int, str]]) -> str:
    n = -1
    s = "none"
    for n, s in pairs:
        if n > 5:
            break
    return f"{n}{s}"


def param_loop(x: int, xs: list[int]) -> int:
    for x in xs:
        pass
    return x


def branch_prebound(flag: bool) -> int:
    i = 100
    if flag:
        for i in range(3):
            pass
    return i


def quo(a: float, b: float) -> float:
    return a // b


def rem(a: float, b: float) -> float:
    return a % b


def ratio(a: float, b: float) -> float:
    return a / b


def strip_all(s: str) -> str:
    return s.strip() + "|" + s.lstrip() + "|" + s.rstrip()


def words(s: str) -> list[str]:
    return s.split()


def spaces(s: str) -> bool:
    return s.isspace()


def money(x: float) -> str:
    return f"{x:.2f}|{x:>8.1f}|{x:08.3f}"


def show(a: float, b: float) -> str:
    return str(a + b)


def parse_int(s: str) -> int:
    return int(s)


def parse_float(s: str) -> float:
    return float(s)


def lazy(xs: list[int]) -> int:
    gen = (x * 2 for x in xs)
    return sum(gen)


def pick(d: dict[str, int | None], k: str) -> int | None:
    return d.get(k)


def narrow(s: str | None) -> int:
    if s is None:
        return -1
    return len(s)


def narrow_assert(n: int | None) -> int:
    assert n is not None
    return n + 1


def narrow_loop(xs: list[int | None]) -> int:
    total = 0
    for x in xs:
        if x is None:
            continue
        total += x
    return total


def titles(s: str) -> list[str]:
    return [s.title(), s.capitalize()]


def rounding(x: float) -> list[float]:
    return [round(x, 2), round(x, 0)]


def grouped(n: int, x: float) -> str:
    return f"{n:,}|{x:,.2f}|{n:>12,}"


def prefixes(s: str) -> list[bool]:
    return [s.startswith(("a", "b")), s.endswith(("x", "yz"))]


def apply(f: Callable[[int], int], n: int) -> int:
    return f(n)


def use_apply(n: int) -> int:
    return apply(lambda v: v * 3, n)


def mixed(n: int) -> str:
    row = {"n": n, "name": "x", "ok": n > 0}
    return json.dumps([n > 0, n, "s", None]) + json.dumps(row)
