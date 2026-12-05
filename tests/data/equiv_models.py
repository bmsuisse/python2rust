import html
import math
import urllib.parse

from pydantic import BaseModel, ValidationError


class Point(BaseModel):
    x: int
    y: int = 0
    label: str | None = None
    tags: list[str] = []


def dumps(x: int) -> str:
    return Point(x=x, tags=["a"]).model_dump_json()


def dumps_clean(x: int) -> str:
    return Point(x=x).model_dump_json(exclude_none=True)


def dump_key(x: int) -> int:
    d = Point(x=x, y=2).model_dump()
    return len(d)


def dump_text(x: int) -> str:
    import json

    return json.dumps(Point(x=x).model_dump())


def parse(s: str) -> str:
    try:
        p = Point.model_validate_json(s)
    except ValidationError:
        return "invalid"
    return f"{p.x},{p.y},{len(p.tags)}"


def moved(x: int) -> str:
    p = Point(x=x, y=1)
    q = p.model_copy(update={"y": 5})
    r = p.model_copy()
    return f"{p.y},{q.y},{r.x}"


def strings(s: str) -> list[str]:
    head, sep, tail = s.partition("=")
    a, b, c = s.rpartition("=")
    return [head, sep, tail, a, b, c, s.casefold(), s.zfill(8), s.ljust(6, "."), s.rjust(6)]


def position(s: str) -> int:
    return s.index("=")


def safe_position(s: str) -> int:
    try:
        return s.index("=")
    except ValueError:
        return -1


def escape(s: str) -> str:
    return html.escape(s)


def encode(s: str) -> list[str]:
    return [
        urllib.parse.quote(s),
        urllib.parse.quote(s, safe=""),
        urllib.parse.quote_plus(s),
        urllib.parse.unquote(urllib.parse.quote(s)),
        urllib.parse.urlencode({"q": s, "n": "1"}),
    ]


def finite(x: float) -> list[bool]:
    return [math.isfinite(x), math.isnan(x), math.isinf(x)]
