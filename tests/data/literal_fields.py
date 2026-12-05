from typing import Literal

from pydantic import BaseModel


class Job(BaseModel):
    status: Literal["queued", "running", "done"] = "queued"
    kind: Literal["a", "b"]


class Other(BaseModel):
    status: Literal["queued", "running", "done"]
