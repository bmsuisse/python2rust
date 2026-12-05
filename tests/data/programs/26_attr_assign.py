from dataclasses import dataclass

from pydantic import BaseModel


@dataclass
class Box:
    n: int
    label: str


class Person(BaseModel):
    name: str = "a"
    age: int = 1


def grow(p: Person) -> int:
    p.age += 1
    p.age = p.age * 2
    return p.age


def local() -> str:
    b = Box(n=1, label="x")
    b.n += 4
    b.label = b.label + "y"
    p = Person()
    p.name = "z"
    p.name += "!"
    return f"{b.n}{b.label}{p.name}{grow(p)}"


def main() -> None:
    print(local())


main()
