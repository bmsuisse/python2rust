"""Pydantic behaviour the generated Rust must reproduce: coercion, constraints, transforms."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Row(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str
    title: str | None = None
    code: Annotated[str, StringConstraints(to_upper=True, pattern=r"^[A-Z]+$")] = "AB"


class Req(BaseModel):
    content: str = Field(min_length=1, pattern=r"\S")
    timeout: int = Field(30, ge=1, le=60)
    ratio: float = Field(0.5, gt=0, lt=1)
    step: int = Field(5, multiple_of=5, ge=0, le=100)
    tags: list[str] = Field(default_factory=list, max_length=2)
    flag: bool = False
    maybe: int | None = Field(ge=0, le=9)
    label: Name = "x"


class Shown(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    shown: str = Field("x", alias="Shown")
    camel_out: int = Field(1, validation_alias="camelIn", ge=0, le=5)


def row(s: str) -> str:
    try:
        return Row.model_validate_json(s).model_dump_json()
    except ValidationError:
        return "invalid"


def req(s: str) -> str:
    try:
        return Req.model_validate_json(s).model_dump_json()
    except ValidationError:
        return "invalid"


def shown(s: str) -> str:
    try:
        return Shown.model_validate_json(s).model_dump_json()
    except ValidationError:
        return "invalid"
