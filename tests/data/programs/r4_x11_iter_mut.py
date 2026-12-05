def main() -> None:
    xs = [1, 2, 3]
    out: list[int] = []
    for x in xs:
        if x == 1:
            xs.append(4)
        out.append(x)
    print(out)
    ys = [1, 2, 3]
    for i, y in enumerate(ys):
        ys[i] = y * 2
    print(ys)


if __name__ == "__main__":
    main()
