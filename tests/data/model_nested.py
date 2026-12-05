from pydantic import BaseModel


class Address(BaseModel):
    street: str
    zip_code: str


class Person(BaseModel):
    name: str
    home: Address
    others: list[Address] = []
    by_label: dict[str, Address] = {}
    pair: tuple[int, str] = (0, "")
    scores: dict[str, float]
    seen: set[int]
