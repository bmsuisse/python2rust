from enum import Enum, StrEnum
from typing import Literal

from pydantic import BaseModel


class Kind(StrEnum):
    """Kinds of thing."""

    ALPHA = "alpha"
    BETA_TWO = "beta-two"


class Rank(Enum):
    FIRST = "first"
    SECOND = "second"


class Thing(BaseModel):
    kind: Kind = Kind.ALPHA
    rank: Rank
    state: Literal["on", "off"] = "on"
    value: int | str
    choice: int | str | None = None
