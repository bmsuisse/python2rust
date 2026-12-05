def collect(a: int, acc: list[int] = []) -> list[int]:
    acc.append(a)
    return acc


def read_only(a: int, seen: list[int] = []) -> int:
    return a + len(seen)
