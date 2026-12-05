from pydantic import BaseModel


class M(BaseModel):
    n: str = ""


def add(xs: list[int]) -> None:
    xs.append(1)


def setn(m: M) -> None:
    m.n = "set"


def fill(d: dict[str, int]) -> None:
    d["k"] = 1


def main() -> None:
    xs: list[int] = []
    add(xs)
    print(len(xs))
    m = M()
    setn(m)
    print(m.n)
    d: dict[str, int] = {}
    fill(d)
    print(len(d))
    ys = xs
    ys.append(2)
    print(len(xs))


main()
