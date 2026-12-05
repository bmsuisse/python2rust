from typing import Literal

from pydantic import BaseModel

CURRENCY = "CHF"
MAX_ITEMS = 100


class Item(BaseModel):
    name: str
    price: int
    kind: Literal["goods", "service"] = "goods"


def make_item(name: str, price: int) -> Item:
    return Item(name=name, price=price)
