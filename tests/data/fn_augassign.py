def run(n: int) -> int:
    total = 0
    total += n
    total -= 1
    total *= 2
    total //= 3
    total %= 5
    ratio = 1.5
    ratio *= 2
    ratio += n
    label = "a"
    label += "b"
    xs = [1]
    xs += [2, 3]
    counts: dict[str, int] = {}
    counts["a"] = 0
    counts["a"] += 1
    return total + len(label) + len(xs) + counts["a"]
