class AppError(Exception):
    pass


class NotFound(AppError):
    def __init__(self, key: str) -> None:
        super().__init__(f"missing {key}")
        self.key = key


def find(k: str) -> int:
    if k == "x":
        raise NotFound(k)
    if k == "v":
        raise ValueError("bad value")
    return 1


def run(k: str) -> str:
    try:
        r = find(k)
        return f"ok {r}"
    except NotFound as e:
        return f"nf {e} {e.key}"
    except AppError:
        return "app"
    except ValueError, TypeError:
        return "vt"
    finally:
        print("finally", k)


def nested() -> None:
    try:
        try:
            raise ValueError("inner")
        except ValueError as e:
            print("caught", e)
            raise
        finally:
            print("inner finally")
    except ValueError as e2:
        print("outer", e2)
    try:
        int("zz")
    except ValueError as e3:
        print("int", e3)
    try:
        d: dict[str, int] = {}
        print(d["q"])
    except KeyError as e4:
        print("key", e4)
    try:
        print(1 // 0)
    except ZeroDivisionError as e5:
        print("zde", e5)


def main() -> None:
    print(run("a"))
    print(run("x"))
    print(run("v"))
    nested()


main()
