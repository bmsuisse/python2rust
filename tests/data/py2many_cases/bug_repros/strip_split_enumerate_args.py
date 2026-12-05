"""Library calls whose extra arguments py2many 0.9 silently drops.

strip("x") becomes trim(); split(",", 1) ignores maxsplit; enumerate(xs, 1) ignores
start; "A1".isupper() is wrong because Rust checks every char. Original input
written for python2rust.
"""


def strip_chars(s: str) -> str:
    return s.strip("x")


def first_field(s: str) -> list[str]:
    return s.split(",", 1)


def numbered(xs: list[str]) -> list[int]:
    out: list[int] = []
    for i, _ in enumerate(xs, 1):
        out.append(i)
    return out


def upper_with_digit(s: str) -> bool:
    return s.isupper()


def main() -> None:
    assert strip_chars("xxhixx") == "hi"
    assert first_field("a,b,c") == ["a", "b,c"]
    assert numbered(["a", "b"]) == [1, 2]
    assert upper_with_digit("A1")
    assert not upper_with_digit("1")
    print("ok")


if __name__ == "__main__":
    main()
