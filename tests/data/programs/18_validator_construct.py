from pydantic import BaseModel, field_validator


class U(BaseModel):
    name: str = "a"

    @field_validator("name")
    @classmethod
    def up(cls, v: str) -> str:
        return v.upper()


class Sub(U):
    extra: str = "e"


def main() -> None:
    print(U(name="bob").name)
    print(Sub(name="bob").model_dump_json())


main()
