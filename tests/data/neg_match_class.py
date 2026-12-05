def shape(p: tuple[int, int]) -> int:
    match p:
        case (0, 0):
            return 0
        case (x, y):
            return x + y
