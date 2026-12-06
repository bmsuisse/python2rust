from typing import NotRequired, TypedDict


class Row(TypedDict):
    id: int
    name: str
    email: NotRequired[str]


class Partial(TypedDict, total=False):
    a: int
    b: str


def row_fields(row: Row) -> tuple[int, str]:
    return row["id"], row["name"]
