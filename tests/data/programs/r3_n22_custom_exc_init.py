class NotFound(Exception):
    def __init__(self, key: str) -> None:
        super().__init__(f"missing {key}")
        self.key = key


def find(k: str) -> int:
    if k == "x":
        raise NotFound(k)
    return 1


def main() -> None:
    print(find("a"))


main()
