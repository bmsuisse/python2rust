def main() -> None:
    d: dict[str, list[int]] = {}
    lst = d.setdefault("a", [])
    lst.append(1)
    d.setdefault("a", []).append(2)
    print(d)
    g: dict[str, list[int]] = {}
    inner = [1]
    g["k"] = inner
    inner.append(5)
    print(g)
    h: dict[str, list[int]] = {}
    h.update(g)
    h["k"].append(7)
    print(g, h)


if __name__ == "__main__":
    main()
