def run(xs: list[int]) -> int:
    if len(xs) > 1:
        return 1
    elif (n := len(xs)) > 0:
        return n
    return 0
