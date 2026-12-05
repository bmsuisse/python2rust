from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict


class Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str = "a"


@dataclass(frozen=True)
class Point:
    x: int


def rename(f: Frozen) -> str:
    f.name = "y"
    return f.name


def move(p: Point) -> int:
    p.x += 1
    return p.x


def reading(f: Frozen, p: Point) -> str:
    return f.name + str(p.x)
