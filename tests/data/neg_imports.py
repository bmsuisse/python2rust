import json
import os.path
from external_analytics import Tally
from math import sqrt
import math
from typing import Optional


def root(x: float) -> float:
    return math.sqrt(x) + sqrt(x) + math.pi


def dump(x: int) -> str:
    return json.dumps(x)


def count(words: list[str]) -> int:
    return len(Tally(words))
