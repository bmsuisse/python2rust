LIMIT: int = 10


def lim() -> int:
    return LIMIT


print(lim())
LIMIT = 20
print(lim())
