import json
import os.path
from collections import Counter
from math import sqrt
import math
from typing import Optional


def root(x: float) -> float:
    return math.sqrt(x) + sqrt(x) + math.pi


def dump(x: int) -> str:
    return json.dumps(x)


def count(words: list[str]) -> int:
    return len(Counter(words))
