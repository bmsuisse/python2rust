from external_sdk import CustomHandle

from pydantic import BaseModel


class Event(BaseModel):
    where: CustomHandle
    name: str


def stamp(e: Event) -> str:
    return e.name
