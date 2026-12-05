import re

DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
WORDS = re.compile(r"\w+", re.I | re.M)
STOP = frozenset({"a", "the"})
ORDER = tuple(["x", "y"])
NAMES = ["k", "v"]
TABLE = dict(zip(["a", "b"], [1, 2]))
EMPTY: dict[str, int] = {}
PREFIXES = ["id-", "ref-"]
LIMIT = 2 * 5


def year(s: str) -> str:
    m = DATE.search(s)
    if m:
        return m.group(1)
    return ""


def words(s: str) -> list[str]:
    return [w for w in WORDS.findall(s) if w not in STOP]


def lookup(k: str) -> int:
    return TABLE.get(k, LIMIT)


def direct(k: str) -> int:
    return TABLE[k] + len(EMPTY)


def joined() -> str:
    out = ""
    for name in ORDER:
        out += name
    return out + "".join(NAMES) + ",".join(sorted(STOP))


def prefixed(s: str) -> bool:
    return any(s.startswith(p) for p in PREFIXES) and len(PREFIXES) == 2


def copied() -> list[str]:
    names = NAMES
    return names
