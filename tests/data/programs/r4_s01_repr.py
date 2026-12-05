from enum import Enum
from dataclasses import dataclass
from pydantic import BaseModel


class Color(Enum):
    RED = "red"


@dataclass
class P:
    x: int


class M(BaseModel):
    n: int


def main() -> None:
    print(repr(Color.RED), str(Color.RED))
    print(f"{Color.RED!r}")
    print(repr(P(1)), str(P(1)))
    m = M(n=1)
    print(repr(m))
    print(str(m))
    print(f"{m!r}")
    print(repr(1.0), repr(True), repr(None))
    print(repr([1, 2]), repr({"a": "b"}))
    print(repr((1,)))


if __name__ == "__main__":
    main()
