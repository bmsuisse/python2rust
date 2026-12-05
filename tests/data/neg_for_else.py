def find(xs: list[int]) -> int:
    for x in xs:
        if x > 3:
            break
    else:
        return -1
    return x
