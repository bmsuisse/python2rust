def ints() -> None:
    print(int(3.7), int(-3.7), int(" 42 "), int("4_2"))
    print(round(2.5), round(3.5), round(-0.5), round(2.675, 2))
    x = 7
    x //= -2
    print(x)
    print(10 / 4, 9 / 3)


def strs() -> None:
    s = "héllo wörld"
    print(len(s), s[1], s[-1], s[::-1], s[1:4])
    print("xxhixx".strip("x"), "abc".count(""), "Hello World".title())
    print("a" * 3, "-".join(["a", "b"]), "abc".find("z"), "abc".upper())


def floats() -> None:
    print(0.1 + 0.2, 1e16, 1e-5, -0.0, 1.0, 100.0, 1e22, 123456789.0 * 10)
    print(float("inf"), float("-inf"), 3.0 == 3)


def colls() -> None:
    xs = [1, 2, 3]
    d = {"b": 1, "a": 2}
    del d["b"]
    d["b"] = 3
    name = ""
    print(1 < 2 < 3, 1 < 3 < 2)
    print(sum([0.1] * 10), sum([1, 2], 10))


def main() -> None:
    ints()
    strs()
    floats()
    colls()


if __name__ == "__main__":
    main()
