def read(path: str) -> str:
    with open(path) as fh:
        return fh.read()
