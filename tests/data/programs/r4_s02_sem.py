def ints() -> None:
    print(-7 // 2, -7 % 2, 7 % -3, divmod(-7, 2))
    print(int(3.7), int(-3.7), int(" 42 "), int("4_2"))
    print(round(2.5), round(3.5), round(-0.5), round(2.675, 2))
    print(2 ** 10, 2 ** -1, abs(-3), True + 1)
    x = 7
    x //= -2
    print(x)
    print(10 / 4, 9 / 3)


def strs() -> None:
    s = "héllo wörld"
    print(len(s), s[1], s[-1], s[::-1], s[1:4])
    print("".split(","), "a,,b".split(","), "  a  b ".split())
    print("xxhixx".strip("x"), "abc".count(""), "Hello World".title())
    print("a" * 3, "-".join(["a", "b"]), "abc".find("z"), "abc".upper())
    print("%d-%s" % (3, "x"), "%5.2f" % 3.14159)
    print("²".isdigit(), "²".isdecimal(), "ß".upper(), "İ".lower())
    print("abc" < "abd", "B" < "a", "x".zfill(3), "ab".center(6, "*"))


def floats() -> None:
    print(0.1 + 0.2, 1e16, 1e-5, -0.0, 1.0, 100.0, 1e22, 123456789.0 * 10)
    print(f"{2.5:.0f} {3.5:.0f} {1234.5678:,.2f} {0.5:%} {7:05d} {255:x}")
    print(float("inf"), float("-inf"), 3.0 == 3)


def colls() -> None:
    print(set([3, 1, 2]), {10, 1, 5})
    print(sorted(["b", "A", "a"]), max([1, 3, 3]), min("bca"))
    print(list(range(5, 0, -2)), list(zip([1, 2, 3], "ab")))
    xs = [1, 2, 3]
    print(xs.pop(0), xs, xs.index(3), 2 in xs)
    xs.insert(-1, 9)
    print(xs)
    d = {"b": 1, "a": 2}
    del d["b"]
    d["b"] = 3
    print(d, list(d), sorted(d.items()))
    name = ""
    print(name or "default", 0 or 5, [] or [1])
    print(1 < 2 < 3, 1 < 3 < 2)
    print(sum([0.1] * 10), sum([1, 2], 10))


def main() -> None:
    ints()
    strs()
    floats()
    colls()


if __name__ == "__main__":
    main()
