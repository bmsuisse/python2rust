def f(n: int) -> int:
    try:
        if n == 0:
            raise ValueError("zero")
        return 10 // n
    except ValueError:
        print("ve")
        return -1
    finally:
        print("finally", n)


def g() -> int:
    total = 0
    for i in range(3):
        try:
            if i == 1:
                continue
            total += i
        finally:
            total += 100
    return total


def main() -> None:
    print(f(2))
    print(f(0))
    print(g())


if __name__ == "__main__":
    main()
