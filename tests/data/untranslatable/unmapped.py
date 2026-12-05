import os
import random
import sys
from collections import Counter
from functools import lru_cache
from somewhere import helper, CONST
import somewhere.deep as deep


@lru_cache(maxsize=None)
def cached(n: int) -> int:
    print("computing", n)
    return n * 2


def side() -> None:
    random.seed(1)
    os.makedirs("/tmp/x_py2rs_never", exist_ok=True)
    helper()
    deep.go(1)
    sys.exit(3)


def uses() -> int:
    c = Counter("aab")
    return c["a"] + CONST


def main() -> None:
    print(cached(2), cached(2))
    print(uses())
    side()
    print("after exit")


main()
