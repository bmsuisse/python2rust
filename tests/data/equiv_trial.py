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
