def fill(n: int) -> list[int]:
    xs = []
    for i in range(n):
        xs.append(i * i)
    xs.extend([1, 2])
    xs.reverse()
    return xs


def last(xs: list[int]) -> int:
    return xs[-1] + xs[0]


def pop_two(xs: list[int]) -> int:
    a = xs.pop()
    b = xs.pop(0)
    return a + b


def order(xs: list[int]) -> list[int]:
    xs.sort()
    return sorted(xs, reverse=True)


def by_len(words: list[str]) -> list[str]:
    return sorted(words, key=lambda w: len(w))


def sort_in_place(words: list[str]) -> None:
    words.sort(key=lambda w: w[0], reverse=True)


def setitem(xs: list[int], i: int) -> None:
    xs[i] = xs[i] + 1
    xs[0] += 5


def concat(a: list[int], b: list[int]) -> list[int]:
    return a + b + [0] * 3


def clone(xs: list[int]) -> list[int]:
    ys = xs.copy()
    return ys
