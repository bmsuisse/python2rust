def main() -> None:
    a = b = [0]
    a.append(1)
    print(a, b)
    x: list[int] = [1, 2]
    y = x
    y.append(3)
    print(x)
    z = x[:]
    z.append(4)
    print(x, z)
    w = list(x)
    w.append(5)
    print(x, w)


if __name__ == "__main__":
    main()
