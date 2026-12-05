def name_or(name: str | None, default: str) -> str:
    return name or default


def length(name: str | None) -> int:
    if name is None:
        return 0
    return len(name)


def present(x: int | None) -> bool:
    return x is not None


def wrap(x: int) -> int | None:
    if x > 0:
        return x
    return None


def pick(a: int | None, b: int | None) -> int | None:
    return a if a is not None else b


def truthy(s: str | None, n: int | None, xs: list[int] | None) -> bool:
    return bool(s) and bool(n) or bool(xs)


def starts(opt: str | None) -> bool:
    return opt == "x" or opt is None


def var() -> int:
    best = None
    for i in range(3):
        if i > 1:
            best = i
    if best is None:
        return -1
    return 0
