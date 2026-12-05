def total(a: int, b: int) -> int:
    return a + b


def run(args: list[int]) -> int:
    return total(*args)
