from dataclasses import dataclass

from pydantic import BaseModel


class P(BaseModel):
    name: str = "a"


@dataclass
class D:
    name: str


def a() -> str:
    d = D(name="x")
    d.name = "y"
    return d.name


def b() -> str:
    p = P()
    p.name = "y"
    return p.name


def c() -> str:
    p: P = P(name="x")
    p.name += "z"
    return p.name


def main() -> None:
    print(a())
    print(b())
    print(c())


main()
