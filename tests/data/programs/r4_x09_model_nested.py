from pydantic import BaseModel


class Inner(BaseModel):
    n: int


class Outer(BaseModel):
    inner: Inner
    tags: list[str]


def main() -> None:
    i = Inner(n=1)
    o = Outer(inner=i, tags=[])
    i.n = 5
    print(o.inner.n)
    o.inner.n = 7
    print(i.n)
    t = o.tags
    t.append("x")
    print(o.tags)


if __name__ == "__main__":
    main()
