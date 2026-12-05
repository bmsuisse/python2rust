def inner() -> None:
    raise KeyError("k")


def main() -> None:
    try:
        inner()
    except KeyError as e:
        print("repr", repr(e))
        print("str", str(e))
        print(f"fmt {e}")
    try:
        raise ValueError("bad value")
    except ValueError as e:
        print(repr(e), e.args)
    try:
        int("zz")
    except ValueError as e:
        print("int:", e)
    try:
        {"a": 1}["b"]
    except KeyError as e:
        print("ke:", e)
    try:
        print(1 // 0)
    except ZeroDivisionError as e:
        print("zde:", e)
    try:
        [1][3]
    except IndexError as e:
        print("ie:", e)


if __name__ == "__main__":
    main()
