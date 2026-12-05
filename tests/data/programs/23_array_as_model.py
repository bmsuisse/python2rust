from pydantic import BaseModel, ValidationError


class S(BaseModel):
    a: str
    b: str = "d"


def check(s: str) -> str:
    try:
        return S.model_validate_json(s).model_dump_json()
    except ValidationError:
        return "invalid"


def main() -> None:
    print(check('["y", "z"]'))


main()
