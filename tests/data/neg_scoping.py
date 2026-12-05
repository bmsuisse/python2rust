total = 0


def bump() -> None:
    global total
    total += 1


def outer(n: int) -> int:
    def inner(k: int) -> int:
        return k + n

    return inner(1)
