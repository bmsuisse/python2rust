from typing import Annotated

from annotated_types import Ge, Le, MaxLen, MinLen
from pydantic import BaseModel, Field, StringConstraints

Percent = Annotated[int, Field(ge=0, le=100)]
Slug = Annotated[str, StringConstraints(min_length=1, max_length=40, pattern=r"^[a-z-]+$")]


class Style(BaseModel):
    opacity: Percent = 100
    slug: Slug
    rank: Annotated[int, Ge(1), Le(10)] = 1
    word: Annotated[str, MinLen(2), MaxLen(9)] = "word"
    note: str = Field("n", json_schema_extra={"example": "sample"})
