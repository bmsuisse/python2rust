from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel


class Record(BaseModel):
    ident: UUID
    created: datetime
    day: date | None = None
    price: Decimal
    blob: bytes
    maybe_blob: bytes | None = None
    anything: Any
    extra: dict[str, Any]
    rows: list[dict[str, Any]]
    lookup: dict[str, int]
    names: set[str]
