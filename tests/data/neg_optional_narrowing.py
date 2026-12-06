def length(name: str | None) -> int:
    if name == "":
        name = None
    if name is None:
        return 0
    return len(name)


def read_after_reset(name: str | None, reset: bool) -> int:
    if name is not None:
        if reset:
            name = None
        return len(name)
    return 0
