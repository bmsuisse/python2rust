def uniq(xs: list[int]) -> set[int]:
    return set(xs)


def collect(xs: list[int]) -> int:
    seen: set[int] = set()
    for x in xs:
        if x in seen:
            continue
        seen.add(x)
    seen.discard(3)
    return len(seen)


def literal() -> set[str]:
    return {"a", "b"}


def merge(a: set[int], b: list[int]) -> None:
    a.update(b)
