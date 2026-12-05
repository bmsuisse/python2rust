"""Trap: dicts iterate and serialise in insertion order.

A hash map with arbitrary order compiles fine and passes any test that does not look at order.
"""

import json


def insertion_order(keys: list[str]) -> list[str]:
    d: dict[str, int] = {}
    for k in keys:
        d[k] = len(d)
    return list(d)


def reinsert_moves_to_end(keys: list[str], victim: str) -> list[str]:
    d = dict.fromkeys(keys, 0)
    if victim in d:
        del d[victim]
        d[victim] = 1
    return list(d)


def overwrite_keeps_position(pairs: list[list[object]]) -> list[list[object]]:
    d: dict[str, object] = {}
    for k, v in pairs:
        d[str(k)] = v
    return [[k, v] for k, v in d.items()]


def to_json(pairs: list[list[object]]) -> str:
    d: dict[str, object] = {}
    for k, v in pairs:
        d[str(k)] = v
    return json.dumps(d)


def union_order(a: dict[str, int], b: dict[str, int]) -> list[list[object]]:
    merged = {**a, **b}
    return [[k, v] for k, v in merged.items()]


def popitem_is_lifo(d: dict[str, int]) -> list[object]:
    key, value = d.popitem()
    return [key, value, list(d)]


def first_key(d: dict[str, int]) -> str:
    for k in d:
        return k
    return ""


def word_counts(words: list[str]) -> list[list[object]]:
    counts: dict[str, int] = {}
    for w in words:
        counts[w] = counts.get(w, 0) + 1
    return [[k, v] for k, v in counts.items()]
