from typing import Any

from pydantic import BaseModel


class Blob(BaseModel):
    payload: Any
    raw: dict
    items: list
    meta: dict[str, Any]
