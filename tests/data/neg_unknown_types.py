from datetime import datetime

from pydantic import BaseModel


class Event(BaseModel):
    when: datetime
    name: str


def stamp(e: Event) -> str:
    return e.name
