from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class C(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=2, max_length=5)
    age: int = Field(ge=0, lt=150)
    score: Annotated[float, Field(gt=0.0, le=1.0)] = 0.5
    code: str = Field(default="AA", pattern=r"^[A-Z]+$")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    a: int


def run(js: str) -> None:
    try:
        print(C.model_validate_json(js).model_dump_json())
    except Exception:
        print("invalid")


def run2(js: str) -> None:
    try:
        print(Strict.model_validate_json(js).model_dump_json())
    except Exception:
        print("invalid")


def main() -> None:
    run('{"name": "  ab  ", "age": 3}')
    run('{"name": "abcdef", "age": 3}')
    run('{"name": "ab", "age": 150}')
    run('{"name": "ab", "age": 1, "score": 0}')
    run('{"name": "ab", "age": 1, "code": "ab"}')
    run('{"name": "ab", "age": 1, "code": "AB\\n"}')
    run2('{"a": 1}')
    run2('{"a": 1, "b": 2}')


main()
