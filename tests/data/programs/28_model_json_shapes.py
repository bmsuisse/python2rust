from pydantic import BaseModel, ConfigDict, ValidationError


class S(BaseModel):
    a: str
    b: int = 1


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    a: str


def check(s: str) -> str:
    try:
        return S.model_validate_json(s).model_dump_json()
    except ValidationError:
        return "invalid"


def strict(s: str) -> str:
    try:
        return Strict.model_validate_json(s).model_dump_json()
    except ValidationError:
        return "invalid"


def main() -> None:
    for text in ['["y", "z"]', '{"a": "x", "a": "y"}', '{"a": "x", "b": 1, "b": "2"}', "null", '"s"', "[]", "{}"]:
        print(check(text))
    print(strict('{"a": "q", "z": 1}'), strict('{"a": "q"}'))


main()
