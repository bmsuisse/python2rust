from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel


@dataclass
class Item:
    name: str
    qty: int = 1
    tags: list[str] = field(default_factory=list)


class Order(BaseModel):
    ident: int
    status: Literal["new", "paid"] = "new"
    note: str | None = None


def make(name: str) -> Item:
    return Item(name, qty=2)


def order(i: int) -> Order:
    return Order(ident=i, status="paid", note="x")


def read(o: Order, it: Item) -> str:
    return it.name + str(o.ident) + str(len(it.tags))


def rename(it: Item) -> None:
    it.name = "changed"
    it.qty += 1
