def kw(fn: int, mut: int, impl: int, struct: int, crate: int, Self: int, move: int, ref: int) -> int:
    loop = fn + mut + impl + struct + crate + Self + move + ref
    return loop


def café(ñ: int) -> int:
    return ñ


def main() -> None:
    print(kw(1, 2, 3, 4, 5, 6, 7, 8), café(3))


main()
