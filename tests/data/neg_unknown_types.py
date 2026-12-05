from pathlib import Path

from pydantic import BaseModel


class Event(BaseModel):
    where: Path
    name: str


def stamp(e: Event) -> str:
    return e.name
