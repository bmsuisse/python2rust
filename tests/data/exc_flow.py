class AppError(Exception):
    pass


class Timeout(AppError):
    pass


def first(xs: list[int]) -> int:
    try:
        return xs[0]
    except IndexError:
        return -1


def by_key(d: dict[str, int], k: str) -> int:
    try:
        return d[k]
    except KeyError:
        return -2


def divide(a: int, b: int) -> int:
    try:
        return a // b
    except ZeroDivisionError:
        return 0


def ratio(a: float, b: float) -> float:
    try:
        return a / b
    except ArithmeticError:
        return -1.0


def number(s: str) -> float:
    try:
        return float(s)
    except ValueError:
        return float("nan") if False else -1.0


def with_else(s: str) -> str:
    try:
        n = int(s)
    except ValueError:
        return "bad"
    else:
        return f"int {n}"


def boom(n: int) -> int:
    if n == 0:
        raise AppError("zero")
    if n == 1:
        raise Timeout("one")
    if n == 2:
        raise KeyError("two")
    return n


def classify(n: int) -> str:
    try:
        boom(n)
    except Timeout:
        return "timeout"
    except AppError as e:
        return f"app:{e}"
    except (KeyError, ValueError):
        return "lookup-or-value"
    return "fine"


def chained(n: int) -> int:
    try:
        return boom(n)
    except AppError:
        raise ValueError("wrapped")


def wrapped_cause(n: int) -> int:
    try:
        return boom(n)
    except KeyError as e:
        raise RuntimeError("from key") from e


def reraise(n: int) -> int:
    try:
        return boom(n)
    except Timeout:
        raise
    except AppError:
        return -1


def nested(a: int, b: int) -> str:
    out = ""
    try:
        try:
            out += str(a // b)
        except ZeroDivisionError:
            out += "z"
            raise AppError("inner")
        out += "!"
    except AppError:
        out += "caught"
    return out


def cleanup(n: int) -> str:
    log = ""
    try:
        boom(n)
        log += "body "
    except AppError:
        log += "handler "
    else:
        log += "else "
    finally:
        log += "finally"
    return log


def finally_propagates(n: int) -> int:
    count = 0
    try:
        boom(n)
    finally:
        count += 1
    return count


def suppressed(d: dict[str, int]) -> int:
    from contextlib import suppress

    total = 0
    with suppress(KeyError):
        total += d["a"]
        total += d["b"]
    return total


def is_instance(n: int) -> bool:
    try:
        boom(n)
    except Exception as e:
        return isinstance(e, AppError)
    return False


def no_return(n: int) -> int | None:
    if n > 0:
        return n
