from pydantic import BaseModel, Field, ValidationError


class Price(BaseModel):
    amount: float = Field(0.0, multiple_of=0.1)


def check(s: str) -> str:
    try:
        return Price.model_validate_json(s).model_dump_json()
    except ValidationError:
        return "invalid"


def main() -> None:
    for c in ['{"amount": 0.3}', '{"amount": 0.7}', '{"amount": 1.1}', '{"amount": 0.25}']:
        print(c, check(c))


main()
