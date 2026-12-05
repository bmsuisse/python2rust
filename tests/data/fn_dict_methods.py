def lookup(d: dict[str, int], key: str) -> int:
    return d.get(key, 0)


def maybe(d: dict[str, int], key: str) -> int | None:
    return d.get(key)


def bump(counts: dict[str, int], key: str) -> None:
    counts[key] = counts.get(key, 0) + 1


def tally(words: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for w in words:
        out[w] = out.get(w, 0) + 1
    return out


def group(words: list[str]) -> dict[int, list[str]]:
    out: dict[int, list[str]] = {}
    for w in words:
        out.setdefault(len(w), []).append(w)
    return out


def drop(d: dict[str, int], key: str) -> int:
    v = d.pop(key, -1)
    return v


def has(d: dict[str, int], key: str) -> bool:
    return key in d and d[key] > 0


def listing(d: dict[str, int]) -> list[str]:
    return list(d.keys()) + [str(v) for v in d.values()]


def merge(a: dict[str, int], b: dict[str, int]) -> None:
    a.update(b)
    del a["x"]
