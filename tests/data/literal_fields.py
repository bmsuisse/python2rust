from typing import Literal

from pydantic import BaseModel


class Job(BaseModel):
    status: Literal["queued", "running", "done"] = "queued"
    kind: Literal["a", "b"]
    retries: Literal[1, 2, 3] = 1


class Other(BaseModel):
    status: Literal["queued", "running", "done"]
