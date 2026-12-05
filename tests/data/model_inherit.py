from pydantic import BaseModel


class Base(BaseModel):
    id: int
    name: str = ""


class Child(Base):
    extra: float = 1.5


class GrandChild(Child):
    flag: bool = False
