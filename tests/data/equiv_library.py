import json


def parse(s: str) -> int:
    data = json.loads(s)
    if isinstance(data, dict):
        return len(data)
    if isinstance(data, list):
        return -len(data)
    return 0


def safe_parse(s: str) -> str:
    try:
        return json.dumps(json.loads(s))
    except ValueError:
        return "invalid"


def roundtrip(s: str) -> str:
    return json.dumps(json.loads(s))


def dump_dict(d: dict[str, int]) -> str:
    return json.dumps(d)


def dump_list(xs: list[str]) -> str:
    return json.dumps(xs)


def field(s: str, key: str) -> str:
    data = json.loads(s)
    value = data.get(key, "none")
    return json.dumps(value)


def kinds(x: int, s: str, xs: list[int]) -> list[bool]:
    return [isinstance(x, int), isinstance(x, str), isinstance(s, str), isinstance(s, (int, float)), isinstance(xs, list), isinstance(xs, (list, tuple))]


def maybe_kind(x: int | None) -> bool:
    return isinstance(x, int)


def last_dot(s: str) -> list[str]:
    return s.rsplit(".", 1)


def lines(s: str) -> list[str]:
    return s.splitlines()
