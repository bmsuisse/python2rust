def pick(flag: bool) -> str:
    if flag:
        label = "yes"
    else:
        label = "no"
    return label


def scan(xs: list[int]) -> int:
    found = -1
    for x in xs:
        if x > 3:
            found = x
            break
    return found


def classify(n: int) -> str:
    if n > 0:
        kind = "pos"
    elif n < 0:
        kind = "neg"
    else:
        kind = "zero"
    return kind


def shadow(n: int) -> str:
    x = n
    x = str(x)
    return x
