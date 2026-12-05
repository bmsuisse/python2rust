from enum import Enum
from typing import Literal


class Shape(Enum):
    CIRCLE = "circle"
    SQUARE = "square"
    TRIANGLE = "triangle"


def sides(s: Shape) -> int:
    match s:
        case Shape.SQUARE:
            return 4
        case Shape.TRIANGLE:
            return 3
        case _:
            return 0


def is_round(s: Shape) -> bool:
    return s == Shape.CIRCLE


def speed(mode: Literal["fast", "slow"]) -> int:
    if mode == "fast":
        return 2
    return 1
