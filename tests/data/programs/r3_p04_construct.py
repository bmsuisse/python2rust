from pydantic import BaseModel


class P(BaseModel):
    x: int
    y: float = 1.0
    label: str = "p"


class Box(BaseModel):
    ps: list[P] = []
    d: dict[str, P] = {}


def main() -> None:
    p = P(x=1)
    print(p.model_dump_json(), p.x, p.y, p.label)
    p.y = 3
    print(p.model_dump_json(), p.y)
    b = Box(ps=[p, P(x=2, y=2.5)])
    b.d["k"] = P(x=3)
    print(b.model_dump_json())
    print(b.model_dump())
    print(p)
    q = p.model_copy(update={"x": 9})
    print(q.x, p.x)


main()
