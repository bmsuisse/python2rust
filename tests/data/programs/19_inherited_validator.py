from pydantic import BaseModel, field_validator


class U(BaseModel):
    name: str = "a"

    @field_validator("name")
    @classmethod
    def up(cls, v: str) -> str:
        return v.upper()


class Sub(U):
    extra: str = "e"


def parse(s: str) -> str:
    return Sub.model_validate_json(s).model_dump_json()


def main() -> None:
    print(parse('{"name": "bob"}'))


main()
