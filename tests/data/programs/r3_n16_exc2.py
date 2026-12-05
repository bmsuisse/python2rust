class AppError(Exception):
    pass


class NotFound(AppError):
    pass


def find(k: str) -> int:
    if k == "x":
        raise NotFound("missing " + k)
    if k == "v":
        raise ValueError("bad")
    if k == "t":
        raise TypeError("tt")
    return 1


def run(k: str) -> str:
    out = ""
    try:
        out = f"ok {find(k)}"
    except AppError as e:
        out = f"app {e}"
    except ValueError, TypeError:
        out = "vt"
    finally:
        print("finally", k)
    return out


def reraise() -> None:
    try:
        try:
            find("x")
        except NotFound as e:
            raise ValueError("wrapped") from e
    except ValueError as e2:
        print("got", e2)


def main() -> None:
    for k in ["a", "x", "v", "t"]:
        print(run(k))
    reraise()


main()
