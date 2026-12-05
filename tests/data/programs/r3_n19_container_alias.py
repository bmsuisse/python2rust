def grid() -> int:
    rows: list[list[int]] = []
    row: list[int] = []
    rows.append(row)
    row.append(1)
    return len(rows[0])


def main() -> None:
    print(grid())


main()
