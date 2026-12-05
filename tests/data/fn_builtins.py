def conv(s: str, n: int, x: float) -> float:
    return float(s) + int(s) + float(n) + int(x)


def lists(s: str) -> int:
    xs = list(s)
    ys = list(range(3))
    zs = set(s)
    d = dict(zip(s, s))
    return len(xs) + len(ys) + len(zs) + len(d) + ord("a")


def show(n: int) -> str:
    print(n, "items")
    return chr(n + 65)


def lens(items: list[str]) -> int:
    return len("abc") + len(items) + len({"a": 1}) + len(range(3))
