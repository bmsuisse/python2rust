from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field


class Color(str, Enum):
    RED = "red"
    BLUE = "blue"


class Item(BaseModel):
    name: str
    qty: int = 1
    price: float = 0.0
    tags: list[str] = []


class Order(BaseModel):
    order_id: int = Field(alias="orderId")
    items: list[Item]
    color: Color = Color.RED
    kind: Literal["a", "b"] = "a"
    note: Optional[str] = None
    child: Optional[Item] = None


def run(js: str) -> None:
    try:
        o = Order.model_validate_json(js)
        print(o.model_dump_json())
        print(o.model_dump_json(by_alias=True))
        print(len(o.items), o.items[0].name, o.color.value, o.kind, o.note)
        o2 = Order.model_validate(o.model_dump())
        print(o2.order_id, o2 == o)
    except Exception:
        print("invalid")


def main() -> None:
    run('{"orderId": 1, "items": [{"name": "x", "qty": "3", "price": 2}]}')
    run('{"orderId": 1, "items": [{"name": "x"}], "color": "blue", "kind": "b", "note": "n", "child": {"name": "c", "tags": ["t"]}}')
    run('{"order_id": 1, "items": []}')
    run('{"orderId": 1, "items": [{"name": "x"}], "color": "green"}')
    run('{"orderId": 1, "items": [{"qty": 2}]}')
    run('{"orderId": 1.0, "items": [{"name": "y", "price": 1}]}')


main()
