class AppError(Exception):
    pass


class NotFound(AppError):
    pass


def find(k: str) -> int:
    if k == "x":
        raise NotFound("missing " + k)
    if k == "v":
        raise ValueError(k)
    return 1


def handle(k: str) -> str:
    try:
        n = find(k)
    except AppError as e:
        return "app:" + str(e)
    except Exception as e:
        return "other:" + str(e)
    else:
        return "ok" + str(n)


def nested(k: str) -> str:
    out = ""
    try:
        try:
            find(k)
        except NotFound:
            out += "inner;"
            raise ValueError("wrapped")
        finally:
            out += "f;"
    except ValueError as e:
        out += "outer:" + str(e)
    return out


def swallow() -> str:
    try:
        int("zz")
    except ValueError as e:
        return "bad:" + str(e)
    return "?"


def lookup(d: dict[str, int], k: str) -> str:
    try:
        return str(d[k])
    except KeyError as e:
        return "nokey:" + str(e)


def idx(xs: list[int], i: int) -> str:
    try:
        return str(xs[i])
    except IndexError as e:
        return "noidx:" + str(e)


def div(a: int, b: int) -> str:
    try:
        return str(a // b)
    except ZeroDivisionError as e:
        return "zero:" + str(e)


def main() -> None:
    for k in ["a", "x", "v"]:
        print(handle(k))
    print(nested("x"), nested("a"))
    print(swallow())
    print(lookup({"a": 1}, "b"), idx([1], 5), div(1, 0))


main()
