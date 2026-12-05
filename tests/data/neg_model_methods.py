from pydantic import BaseModel, field_validator


class Box(BaseModel):
    size: int = 1

    @field_validator("size")
    @classmethod
    def positive(cls, v: int) -> int:
        return v

    def area(self) -> int:
        return self.size * self.size

    class Config:
        frozen = True

    extra_attr = 5
