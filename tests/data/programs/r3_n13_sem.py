from typing import Optional


def pick(s: str, n: int) -> str:
    a = s or "default"
    b = n or 5
    c = s and "yes"
    d = n and 7
    return f"{a}|{b}|{c}|{d}"


def arith(a: int, b: int, x: float) -> str:
    return f"{a // b}|{a % b}|{x % 2.5}|{-x // 2}|{round(x, 1)}|{round(-x)}|{a ** 2}|{a / b}|{x * 2}|{int(x)}|{float(a)}"


def cmp(a: int, b: int, c: int) -> str:
    return f"{a < b < c}|{a == b == c}|{a != b}|{'abc' < 'abd'}|{'B' < 'a'}|{(1, 2) < (1, 3)}"


def strs(s: str) -> str:
    parts = s.split()
    return f"{len(parts)}|{s.find('b')}|{s.count('a')}|{s.replace('a', 'X', 1)}|{s * 2}|{s[-1]}|{s[1:-1]}|{s.title()}|{s.startswith('a')}|{'b' in s}|{s.zfill(8)}|{s.lstrip('a')}|{s.rsplit(' ', 1)[0]}"


def opt(v: Optional[int]) -> str:
    if v is None:
        return "none"
    w = v + 1
    return f"some {w}"


def loops(n: int) -> str:
    out = ""
    for i in range(n, 0, -2):
        out += str(i)
    j = 0
    while j < n:
        j += 3
        if j == 6:
            continue
        out += "w" + str(j)
    for i, ch in enumerate("ab", start=1):
        out += f"{i}{ch}"
    return out


def main() -> None:
    print(pick("", 0))
    print(pick("s", 3))
    print(arith(7, -2, 5.5))
    print(arith(-7, 2, -0.5))
    print(cmp(1, 2, 3))
    print(cmp(2, 2, 2))
    print(strs("a b ab a"))
    print(opt(None), opt(3))
    print(loops(7))
    big = 2 ** 62
    print(big + big // 2)
    print(max(1, 2.5), min(3, 2), max("a", "b"))


main()
