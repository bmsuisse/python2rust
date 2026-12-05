def parse(s: str) -> int:
    try:
        return int(s)
    except ValueError:
        return 0


def safe(s: str) -> int:
    n = 1
    try:
        n = int(s)
    except (ValueError, TypeError):
        pass
    finally:
        n += 1
    return n
