from pydantic import BaseModel, ConfigDict


class Frozen(BaseModel):
    name: str = "a"


def frozen() -> str:
    f = Frozen(name="x")
    f.name = "y"
    return "mutated " + f.name


def main() -> None:
    print(frozen())


main()
