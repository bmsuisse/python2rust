def inner() -> None:
    raise KeyError("k")


def mid() -> None:
    try:
        inner()
    except KeyError:
        print("mid saw")
        raise


def main() -> None:
    try:
        mid()
    except KeyError as e:
        print("top", repr(e))
    try:
        mid()
    except Exception as e:
        print("exc", type(e).__name__)


if __name__ == "__main__":
    main()
