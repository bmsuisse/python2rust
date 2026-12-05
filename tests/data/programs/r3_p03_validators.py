from pydantic import BaseModel, field_validator, model_validator


class U(BaseModel):
    name: str
    lo: int = 0
    hi: int = 10

    @field_validator("name")
    @classmethod
    def up(cls, v: str) -> str:
        return v.upper()

    @model_validator(mode="after")
    def check(self) -> "U":
        if self.lo > self.hi:
            raise ValueError("lo>hi")
        return self


def main() -> None:
    try:
        print(U.model_validate_json('{"name": "bob", "lo": 5, "hi": 1}').model_dump_json())
    except Exception:
        print("invalid")
    print(U.model_validate_json('{"name": "bob"}').model_dump_json())


main()
