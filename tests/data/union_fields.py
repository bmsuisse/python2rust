from pydantic import BaseModel


class Value(BaseModel):
    ident: int | str
    amount: int | float
    maybe: int | str | None = None
    data: str | list[str]
