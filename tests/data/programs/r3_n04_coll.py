def coll() -> None:
    xs: list[int] = [5, 3, 9, 1]
    words: list[str] = ["bb", "a", "ccc", "dd"]
    print(sorted(xs), sorted(xs, reverse=True))
    print(sorted(words, key=len), max(words, key=len), min(words, key=len))
    print(sorted(words, key=lambda w: (-len(w), w)))
    d: dict[str, int] = {"z": 1, "a": 2, "m": 3}
    d["b"] = 4
    del d["z"]
    d["z"] = 5
    for k, v in d.items():
        print(k, v, end=";")
    print()
    print(list(d.keys()), list(d.values()), len(d), "a" in d)
    s: set[int] = {3, 1, 2}
    print(len(s), 2 in s, sorted(s))
    print(xs[1:3], xs[::-1], xs[-2:], xs[:-1], xs[::2], words[1][::-1])
    t: tuple[int, str] = (1, "x")
    print(t, t[0], t[1])
    print(xs, words, d)
    print([x * 2 for x in xs if x > 2], {w: len(w) for w in words}, {x % 2 for x in xs})
    print(sum(xs), sum([0.5, 1.5]), any(x > 8 for x in xs), all(x > 0 for x in xs))
    print(list(enumerate(words))[:2], list(zip(xs, words)))
    print("-".join(words), "a,b,,c".split(","), "  x ".strip(), "abc".upper(), "x".join(["1", "2"]))


def main() -> None:
    coll()


main()
