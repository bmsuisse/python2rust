from functools import lru_cache


@lru_cache(maxsize=None)
def cached(n: int) -> int:
    print("computing", n)
    return n * 2


def main() -> None:
    print(cached(2) + cached(2))


main()
