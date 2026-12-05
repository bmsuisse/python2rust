def main() -> None:
    d = {"a": 1}
    try:
        xs = [d[k] for k in ["a", "b"]]
        print(xs)
    except KeyError as e:
        print("KE", e)
    try:
        ys = {k: 10 // v for k, v in {"p": 1, "q": 0}.items()}
        print(ys)
    except ZeroDivisionError:
        print("ZDE")
    lst = [1, 2]
    try:
        print(lst[5])
    except IndexError:
        print("IE")


if __name__ == "__main__":
    main()
