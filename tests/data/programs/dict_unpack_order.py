def mutate(source: dict[str, int]) -> int:
    source["a"] = 9
    return 4


def main() -> None:
    left = {"a": 1, "b": 2}
    right = {"c": 3, "b": 8}
    merged = {"b": 0, **left, "new": mutate(left), **right}
    for key in merged:
        print(key, merged[key])
    print(left["a"])
    print({**{}, "empty": 0, **{}}["empty"])
    nested = {"values": [1]}
    copied = {**nested}
    copied["values"].append(8)
    print(nested["values"][1])
    union = {k: v for k, v in left.items() if k != "b"} | {"new": 4, "a": 5}
    for key in union:
        print(key, union[key])


if __name__ == "__main__":
    main()
