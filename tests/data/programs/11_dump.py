import json

from pydantic import BaseModel, Field


class Inner(BaseModel):
    v: float = 1.0
    note: str | None = None


class Outer(BaseModel):
    name: str = "é"
    inner: Inner | None = None
    items: list[Inner] = []
    alias_f: str = Field("q", alias="aliasF")
    maybe: float | None = None


def main() -> None:
    o = Outer(inner=Inner(v=1e16), items=[Inner(v=0.1 + 0.2, note="n"), Inner(v=-0.0)])
    print(o.model_dump_json())
    print(o.model_dump_json(exclude_none=True))
    print(json.dumps(o.model_dump()))
    print(json.dumps({"a": "é", "b": [1, 2.5, None]}))
    print(json.dumps({"a": 1}, indent=2))
    print(json.dumps({"k": 1e-7, "z": 100.0, "t": True}))
    print(json.dumps("tab\there "))
    d = o.model_dump()
    print(len(d))
    print(Outer.model_validate_json('{"aliasF": "x", "alias_f": "y"}').alias_f)
    print(Outer.model_validate_json('{"alias_f": "y"}').alias_f)


main()
