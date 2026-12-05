from typing import Generic, TypeVar

from pydantic import BaseModel

T = TypeVar("T")


class Node(BaseModel):
    name: str
    children: list["Node"] = []


class Page(BaseModel, Generic[T]):
    items: list[T]
