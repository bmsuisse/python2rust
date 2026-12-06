from typing import Any


def merged(defaults: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    return {"theme": "base", **defaults, "scale": 2, **overrides}


def shallow_copy(source: dict[str, list[int]]) -> dict[str, list[int]]:
    return {**source}


def replace_key(row: dict[str, Any], key: str, replacement: str) -> dict[str, Any]:
    return {k: v for k, v in row.items() if k != key} | {replacement: row[key]}
