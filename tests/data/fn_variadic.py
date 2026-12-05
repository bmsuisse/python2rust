def total(*nums: int) -> int:
    s = 0
    for n in nums:
        s += n
    return s


def build(name: str, **extra: str) -> dict[str, str]:
    out = {"name": name}
    for k, v in extra.items():
        out[k] = v
    return out


def use() -> int:
    d = build("x", a="1", b="2")
    return total(1, 2, 3) + len(d)
