from typing import Literal

from pydantic import BaseModel


class Retry(BaseModel):
    attempts: Literal[1, 2, 3] = 1
