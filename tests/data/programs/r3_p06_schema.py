from typing import Optional

from pydantic import BaseModel, Field


class Item(BaseModel):
    display_name: str = Field(alias="displayName", min_length=1)
    qty: int = 1


class Order(BaseModel):
    order_id: str = Field(alias="orderId")
    items: list[Item] = []
    note: Optional[str] = None
