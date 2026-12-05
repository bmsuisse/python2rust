import base64
import hashlib
import re

from pydantic import BaseModel, Field

WORD = re.compile(r"\w+")


class Q(BaseModel):
    n: int = Field(1, ge=0, le=5)


def go(s: str) -> str:
    h = hashlib.sha256(s.encode()).hexdigest()[:8]
    b = base64.b64encode(s.encode()).decode()
    return ",".join(WORD.findall(s)) + h + b + Q.model_validate_json('{"n": "3"}').model_dump_json()


def main() -> None:
    print(go("hé llo"))


main()
