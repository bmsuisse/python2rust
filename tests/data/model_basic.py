"""Ticketing models."""
from pydantic import BaseModel, Field


class Ticket(BaseModel):
    """A support ticket."""

    title: str = Field(min_length=1, max_length=80, description="Short summary")
    priority: int = Field(default=3, ge=1, le=5)
    done: bool = False
    tags: list[str] = Field(default_factory=list)
