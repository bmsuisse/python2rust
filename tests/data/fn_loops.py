def total(n: int) -> int:
    acc = 0
    for i in range(n):
        acc += i
    return acc


def evens(n: int) -> list[int]:
    out = []
    for i in range(0, n, 2):
        out.append(i)
    return out


def countdown(n: int) -> list[int]:
    out: list[int] = []
    for i in range(n, 0, -1):
        out.append(i)
    return out


def first_big(xs: list[int]) -> int:
    for x in xs:
        if x > 10:
            return x
    return -1


def collatz(n: int) -> int:
    steps = 0
    while n != 1:
        if n % 2 == 0:
            n = n // 2
        else:
            n = 3 * n + 1
        steps += 1
        if steps > 1000:
            break
    return steps


def skip_odd(xs: list[int]) -> int:
    s = 0
    for x in xs:
        if x % 2 == 1:
            continue
        s += x
    return s
