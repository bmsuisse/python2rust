def apply_all(xs: list[int]) -> list[int]:
    double = lambda x: x * 2
    return [double(x) for x in xs]


def ranked(words: list[str]) -> list[str]:
    return sorted(words, key=lambda w: (len(w)))


def adder() -> int:
    add = lambda a, b: a + b
    return add(1, 2)
