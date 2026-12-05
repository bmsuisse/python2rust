"""Trap: str.split() with no argument splits on runs of any whitespace and drops empty fields.

split(" ") keeps empty strings; Rust's split_whitespace and split(' ') each match only one of them.
"""


def words(s: str) -> list[str]:
    return s.split()


def split_space(s: str) -> list[str]:
    return s.split(" ")


def split_limit(s: str, n: int) -> list[str]:
    return s.split(None, n)


def rsplit_limit(s: str, n: int) -> list[str]:
    return s.rsplit(None, n)


def normalise(s: str) -> str:
    return " ".join(s.split())


def lines(s: str) -> list[str]:
    return s.splitlines()


def split_newline(s: str) -> list[str]:
    return s.split("\n")


def csv_fields(s: str) -> list[str]:
    return s.split(",")


def strip_all(s: str) -> str:
    return s.strip()


def count_words(s: str) -> int:
    return len(s.split())
