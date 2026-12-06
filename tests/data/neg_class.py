class DynamicCounter:
    def __init__(self, start) -> None:
        self.n = start

    def bump(self) -> int:
        self.n += 1
        return self.n
