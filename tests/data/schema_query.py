from pydantic import BaseModel, Field


class ListQuery(BaseModel):
    search: str | None = Field(default=None, min_length=1, max_length=200)
    top: int = Field(default=25, ge=1, le=200)
    cursor: str | None = None


class ListBody(BaseModel):
    items: list[str]
