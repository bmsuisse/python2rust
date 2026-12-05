def raised(k: str) -> str:
    try:
        raise KeyError(k)
    except KeyError as e:
        return "key:" + str(e)


def int_key(d: dict[int, str], k: int) -> str:
    try:
        return d[k]
    except KeyError as e:
        return "nokey:" + str(e) + f"|{e}"


def lists(xs: list[int], i: int) -> str:
    try:
        return str(xs[i])
    except IndexError as e:
        return str(e)


def zeros(a: int, b: int, x: float, y: float) -> list[str]:
    out = []
    try:
        out.append(str(a // b))
    except ZeroDivisionError as e:
        out.append(str(e))
    try:
        out.append(str(a % b))
    except ZeroDivisionError as e:
        out.append(str(e))
    try:
        out.append(str(x / y))
    except ZeroDivisionError as e:
        out.append(str(e))
    try:
        out.append(str(x // y))
    except ZeroDivisionError as e:
        out.append(str(e))
    try:
        out.append(str(x % y))
    except ZeroDivisionError as e:
        out.append(str(e))
    return out


def bare() -> str:
    try:
        raise KeyError
    except KeyError as e:
        return "[" + str(e) + "]"


def main() -> None:
    print(raised("it's"), raised(""))
    print(int_key({1: "a"}, 2), int_key({}, -7))
    print(lists([1], 3), lists([], -1))
    print(",".join(zeros(1, 0, 1.0, 0.0)))
    print(bare())


main()
