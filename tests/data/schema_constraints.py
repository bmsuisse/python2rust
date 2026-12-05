"""Models with every constraint kind."""
from typing import Annotated

from pydantic import BaseModel, Field


class Limits(BaseModel):
    """Numeric and string limits."""

    top: int = Field(default=25, ge=1, le=200, description="Page size")
    ratio: float = Field(0.5, gt=0, lt=1)
    step: int = Field(default=5, multiple_of=5)
    name: str = Field(min_length=1, max_length=80, pattern=r"^[a-z]+$")
    tags: list[str] = Field(default_factory=list, min_length=0, max_length=10)
    label: str = Field(default="x", examples=["alpha", "beta"], deprecated=True)
    code: Annotated[str, Field(min_length=2, max_length=2)] = "ab"
    count: Annotated[int, Field(ge=0)] = 0
