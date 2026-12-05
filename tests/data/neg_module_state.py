CACHE: dict[str, int] = {}
SEEN = []


def remember(k: str) -> int:
    CACHE[k] = 1
    return len(CACHE)


def note(k: str) -> None:
    SEEN.append(k)
