class Row:
    def __init__(self, v: int) -> None:
        self.v = v


def add(rows: list[Row], r: Row) -> None:
    rows.append(r)


def main() -> None:
    rows: list[Row] = []
    r = Row(1)
    add(rows, r)
    r.v = 99
    print(rows[0].v)


if __name__ == "__main__":
    main()
