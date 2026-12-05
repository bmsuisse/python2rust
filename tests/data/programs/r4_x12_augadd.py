def main() -> None:
    a = [1]
    b = a
    b += [2]
    print(a)
    c = [1]
    d = c
    d = d + [2]
    print(c, d)
    s: dict[str, list[int]] = {"k": []}
    s["k"] += [1]
    print(s)


if __name__ == "__main__":
    main()
