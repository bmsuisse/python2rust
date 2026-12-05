class AppError(Exception):
    """Base of the application errors."""


class NotFound(AppError):
    pass


def parse(s: str) -> int:
    try:
        return int(s)
    except ValueError:
        return 0


def check(n: int) -> int:
    if n < 0:
        raise ValueError("negative")
    return n * 2


def lookup(d: dict[str, int], k: str) -> int:
    if k not in d:
        raise NotFound(f"missing {k}")
    return d[k]


def safe_lookup(d: dict[str, int], k: str) -> int:
    try:
        return lookup(d, k)
    except NotFound:
        return -1


def catch_base(d: dict[str, int], k: str) -> str:
    try:
        lookup(d, k)
    except AppError as e:
        return f"app: {e}"
    return "ok"
