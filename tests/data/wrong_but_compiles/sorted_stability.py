"""Trap: sorted/min/max are stable and key-based, and reverse=True keeps the original tie order.

An unstable sort or reversing a sorted list reorders elements that compare equal.
"""


def sort_by_len(words: list[str]) -> list[str]:
    return sorted(words, key=len)


def sort_by_len_reverse(words: list[str]) -> list[str]:
    return sorted(words, key=len, reverse=True)


def reverse_of_sorted(words: list[str]) -> list[str]:
    return list(reversed(sorted(words, key=len)))


def sort_pairs_by_second(pairs: list[list[int]]) -> list[list[int]]:
    return sorted(pairs, key=lambda p: p[1])


def shortest(words: list[str]) -> str:
    return min(words, key=len)


def longest(words: list[str]) -> str:
    return max(words, key=len)


def sort_ignoring_case(words: list[str]) -> list[str]:
    return sorted(words, key=str.lower)


def sort_default(words: list[str]) -> list[str]:
    return sorted(words)


def sort_tuples(pairs: list[list[int]]) -> list[list[int]]:
    return [list(t) for t in sorted(tuple(p) for p in pairs)]


def sort_in_place_result(xs: list[int]) -> list[object]:
    result = xs.sort()
    return [result, xs]
