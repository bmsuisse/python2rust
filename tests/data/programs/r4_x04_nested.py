def main() -> None:
    d: dict[str, list[int]] = {"a": [1]}
    d["a"].append(2)
    x = d["a"]
    x.append(3)
    print(d)
    m: list[list[int]] = [[0], [1]]
    row = m[0]
    row.append(9)
    print(m)


if __name__ == "__main__":
    main()
