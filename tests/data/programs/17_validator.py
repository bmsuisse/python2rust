from pydantic import BaseModel, ValidationError, field_validator, model_validator, computed_field


class U(BaseModel):
    name: str = "a"

    @field_validator("name")
    @classmethod
    def no_x(cls, v: str) -> str:
        if "x" in v:
            raise ValueError("no x")
        return v.upper()

    @computed_field
    @property
    def size(self) -> int:
        return len(self.name)


def check(s: str) -> str:
    try:
        return U.model_validate_json(s).model_dump_json()
    except ValidationError:
        return "invalid"


def main() -> None:
    print(check('{"name": "bob"}'))
    print(check('{"name": "xy"}'))


main()
