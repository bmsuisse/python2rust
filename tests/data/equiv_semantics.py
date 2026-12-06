"""Pure functions whose Rust translation must give the same answers as Python."""

import base64
import math
import re


def fib(n: int) -> int:
    a, b = 0, 1
    for _ in range(n):
        a, b = b, a + b
    return a


def swap_sum(x: int, y: int) -> int:
    x, y = y, x - y
    return x * 10 + y


def floor_ops(a: int, b: int) -> list[int]:
    return [a // b, a % b]


def float_floor_ops(a: float, b: float) -> list[float]:
    return [a // b, a % b]


def round_half(x: float) -> int:
    return round(x)


def slice_text(s: str, i: int, j: int) -> str:
    return s[i:j]


def edges(s: str) -> list[str]:
    return [s[0], s[-1], s[1:], s[:-1], s[::-1]]


def split_ws(s: str) -> list[str]:
    return s.split()


def split_sep(s: str) -> list[str]:
    return s.split(",")


def by_length(words: list[str]) -> list[str]:
    return sorted(words, key=lambda w: len(w))


def by_length_desc(words: list[str]) -> list[str]:
    return sorted(words, key=lambda w: len(w), reverse=True)


def order(keys: list[str]) -> dict[str, int]:
    d: dict[str, int] = {}
    for k in keys:
        d[k] = len(k)
    d["first"] = 0
    return d


def pop_order(keys: list[str]) -> list[str]:
    d = {k: 1 for k in keys}
    d.pop("b", 0)
    d["b"] = 2
    return list(d.keys())


def truth(s: str, n: int, xs: list[int], d: dict[str, int], o: int | None) -> list[str]:
    out = []
    if s:
        out.append("s")
    if n:
        out.append("n")
    if xs:
        out.append("xs")
    if d:
        out.append("d")
    if o:
        out.append("o")
    if not s and not n:
        out.append("neither")
    return out


def is_none(o: int | None) -> list[bool]:
    return [o is None, o is not None, o == 0]


def chain(a: int, b: int, c: int) -> list[bool]:
    return [a < b < c, a <= b <= c, a == b == c, a < b > c]


def divide(a: int, b: int) -> float:
    return a / b


def mixed(a: int, b: float) -> float:
    return a / 2 + b * 3 - 1


def repeat(s: str, n: int) -> str:
    return s * n + "|" + "ab" * 2


def membership(s: str, xs: list[int], d: dict[str, int], k: str, n: int) -> list[bool]:
    return [k in s, n in xs, k in d, n not in xs, k in ("a", "b"), n in (1, 2, 3)]


def neg_index(xs: list[int]) -> list[int]:
    return [xs[-1], xs[-2], xs[0], xs[len(xs) - 1]]


def ranges(a: int, b: int, c: int) -> list[int]:
    return list(range(a, b, c))


def range_forms(n: int) -> list[int]:
    return list(range(n)) + list(range(2, n)) + list(range(n, 0, -2))


def pairing(xs: list[str], ys: list[int]) -> list[str]:
    out = []
    for i, (x, y) in enumerate(zip(xs, ys)):
        out.append(f"{i}{x}{y}")
    return out


def enumerate_from(xs: list[str]) -> list[int]:
    return [i for i, _ in enumerate(xs, 5)]


def tally(words: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for w in words:
        out[w] = out.get(w, 0) + 1
    return out


def text_ops(s: str) -> list[str]:
    return [s.strip(), s.lower(), s.upper(), s.replace("a", "bb")]


def starts_ends(s: str, p: str) -> list[bool]:
    return [s.startswith(p), s.endswith(p), s.find(p) > -1, s.count(p) > 1]


def fmt(x: float, n: int) -> str:
    return f"{x:.2f}|{n:>5}|{n:<5}|{n:05d}|{x}|{n}|{x:8.1f}"


def minmax(xs: list[int]) -> list[int]:
    return [min(xs), max(xs), sum(xs), len(xs), min(xs, default=0)]


def sums(xs: list[float]) -> float:
    return sum(xs) + sum(x * x for x in xs)


def collatz(n: int) -> int:
    steps = 0
    while n != 1:
        n = n // 2 if n % 2 == 0 else 3 * n + 1
        steps += 1
    return steps


def accumulate(xs: list[int]) -> list[int]:
    out = []
    total = 0
    for x in xs:
        total += x
        out.append(total)
    return out


def comprehension(xs: list[int]) -> list[int]:
    return [x * x for x in xs if x % 2 == 1 and x > 0]


def inverse(d: dict[str, int]) -> dict[int, str]:
    return {v: k for k, v in d.items()}


def grid(n: int) -> list[tuple[int, int]]:
    return [(i, j) for i in range(n) for j in range(n) if i < j]


def flags(a: bool, b: bool) -> list[bool]:
    return [a and b, a or b, not a, a and not b]


def clamp(x: int, lo: int, hi: int) -> int:
    if x < lo:
        return lo
    elif x > hi:
        return hi
    return x


def walrus_len(xs: list[int]) -> int:
    if (n := len(xs)) > 2:
        return n * 2
    return n


def name_or(name: str | None, default: str) -> str:
    return name or default


def pick(a: int | None, b: int | None) -> int | None:
    return a if a is not None else b


def match_cmd(cmd: str) -> int:
    match cmd:
        case "go" | "run":
            return 1
        case "stop":
            return 2
        case _:
            return 0


def first_word_len(s: str) -> int:
    parts = s.split()
    return len(parts[0])


def power(a: int, b: int) -> int:
    return a**3 + (-a) ** 2 + b**2


def huge_pow(a: int) -> int:
    return a**40


def big_mul(a: int, b: int) -> int:
    return a * b


def big_sum(xs: list[int]) -> int:
    return sum(xs)


def negate(a: int) -> int:
    return -a


def int_from(s: str, x: float) -> list[int]:
    return [int(s), int(x), abs(int(x))]


def char_codes(s: str) -> list[int]:
    return [ord(c) for c in s]


def unicode_len(s: str) -> list[int]:
    return [len(s), len(s[1:]), len(s.upper())]


def shadow_types(n: int) -> str:
    x = n
    x = str(x) + "!"
    return x


def loop_else_free(xs: list[int]) -> int:
    found = -1
    for i, x in enumerate(xs):
        if x > 3:
            found = i
            break
    return found


def true_div(a: int, b: int) -> tuple[float, int]:
    return (a / b, a // b)


def operands(
    a: str, b: str, xs: list[int], ys: list[int], n: int, m: int
) -> tuple[str, str, list[int], list[int], int, int]:
    return (a or b, a and b, xs or ys, xs and ys, n or m, n and m)


def or_chain(a: int, b: int, c: int) -> int:
    return a or b or c


def helper_len(k: str) -> int:
    return len(k)


def eager_default(d: dict[str, int], k: str) -> int:
    return d.get(k, helper_len(k))


def truncations(x: float) -> tuple[int, int, int, int, int]:
    return (int(x), round(x), math.floor(x), math.ceil(x), math.trunc(x))


def float_sum(xs: list[float]) -> float:
    return sum(xs)


def int_big(x: float) -> int:
    return int(x)


def del_key(d: dict[str, int], k: str) -> dict[str, int]:
    e = d.copy()
    del e[k]
    return e


def delimiter_lengths(start: str | None, words: list[str]) -> list[int]:
    tag = start
    lengths: list[int] = []
    for word in words:
        if tag is not None:
            if word == tag:
                lengths.append(len(tag))
                tag = None
                continue
            lengths.append(len(tag))
        else:
            tag = word
    return lengths


def regex_year(text: str) -> str:
    found = re.search(r"(\d{4})-\d{2}", text)
    year = ""
    if found:
        year = found.group(1)
    return year



def decode_base64(text: str) -> str:
    try:
        return base64.b64decode(text).decode()
    except ValueError:
        return "bad"
