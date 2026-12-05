def main() -> None:
    a = [3, 1, 2]
    b = sorted(a)
    print(a, b)
    c = a
    c.sort()
    print(a)
    d = {"x": 1}
    e = d.copy()
    e["y"] = 2
    print(d, e)
    f = d
    f["z"] = 3
    print(d)


if __name__ == "__main__":
    main()
