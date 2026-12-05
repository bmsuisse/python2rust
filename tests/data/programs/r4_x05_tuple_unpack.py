def main() -> None:
    a: list[int] = [1]
    b, c = a, a
    b.append(2)
    print(a, c)
    p: list[int] = []
    q: list[int] = []
    p, q = q, p
    p.append(1)
    print(p, q)


if __name__ == "__main__":
    main()
