"""str length, find and slicing count code points, not UTF-8 bytes.

py2many 0.9 emits s.len() as i32, a byte-offset find() and byte slicing, which all
differ on non-ASCII text. Original input written for python2rust.
"""


def length(s: str) -> int:
    return len(s)


def find_l(s: str) -> int:
    return s.find("l")


def head(s: str, n: int) -> str:
    return s[:n]


def last(s: str) -> str:
    return s[-1]


def main() -> None:
    s = "héllo"
    assert length(s) == 5
    assert find_l(s) == 2
    assert head(s, 2) == "hé"
    assert last(s) == "o"
    assert s[::-1] == "olléh"
    print("ok")


if __name__ == "__main__":
    main()
