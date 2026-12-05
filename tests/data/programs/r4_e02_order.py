class AppError(Exception):
    pass


class NotFound(AppError):
    pass


def find(k: str) -> int:
    if k == "x":
        raise NotFound(k)
    if k == "y":
        raise KeyError(k)
    return 1


def main() -> None:
    for k in ["a", "x", "y"]:
        try:
            print(find(k))
        except (KeyError, NotFound) as e:
            print("caught", type(e).__name__, e)
        except AppError:
            print("app")
    try:
        try:
            find("x")
        except NotFound as e:
            raise ValueError("wrapped") from e
    except ValueError as e:
        print("VE", e, type(e.__cause__).__name__)


if __name__ == "__main__":
    main()
