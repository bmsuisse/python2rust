def length(name: str | None) -> int:
    if name == "":
        name = None
    if name is None:
        return 0
    return len(name)
