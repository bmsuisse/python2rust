def indexed(names: list[str]) -> list[str]:
    out = []
    for i, name in enumerate(names):
        out.append(f"{i}:{name}")
    return out


def indexed_from_one(names: list[str]) -> int:
    n = 0
    for i, _ in enumerate(names, 1):
        n += i
    return n


def pairs(a: list[int], b: list[str]) -> list[str]:
    out = []
    for x, y in zip(a, b):
        out.append(y * x)
    return out


def dump(d: dict[str, int]) -> int:
    n = 0
    for k, v in d.items():
        n += len(k) + v
    return n


def backwards(xs: list[int]) -> list[int]:
    return list(reversed(xs))


def chars(s: str) -> int:
    n = 0
    for c in s:
        if c == "a":
            n += 1
    return n
