from typing import Optional

from pydantic import BaseModel


class Profile(BaseModel):
    name: str
    nickname: Optional[str] = None
    age: int | None = None
    score: float = 0.0
    bio: str = ""
    level: int = 7
    ratio: float = 0.5
    greeting: str = "hello"
