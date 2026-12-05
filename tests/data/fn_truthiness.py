def check(s: str, n: int, x: float, xs: list[int], d: dict[str, int], ok: bool) -> bool:
    if s:
        return True
    if not n:
        return False
    if x or xs or d:
        return not ok
    while xs:
        xs.pop()
    return bool(s) or bool(xs)
