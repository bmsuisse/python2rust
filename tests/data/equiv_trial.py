"""Regressions found by porting trials: outputs that compiled but were wrong."""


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
