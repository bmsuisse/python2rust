import base64
import hashlib
import logging
import re
import time
import uuid

logger = logging.getLogger(__name__)


def slugify(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def year_of(s: str) -> str:
    m = re.search(r"(\d{4})-(\d{2})", s)
    if m:
        return m.group(1) + "/" + m.group(2)
    return "none"


def parts(s: str) -> list[str]:
    return re.findall(r"\w+", s)


def split_commas(s: str) -> list[str]:
    return re.split(r"\s*,\s*", s)


def swap(s: str) -> str:
    return re.sub(r"(\w+)@(\w+)", r"\2 at \1", s)


def is_number(s: str) -> bool:
    return re.fullmatch(r"-?\d+", s) is not None


def starts_ab(s: str) -> bool:
    return bool(re.match(r"ab", s))


def digest(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def md5(s: str) -> str:
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def b64(s: str) -> str:
    return base64.b64encode(s.encode()).decode()


def unb64(s: str) -> str:
    return base64.b64decode(s).decode()


def safe_unb64(s: str) -> str:
    try:
        return base64.b64decode(s).decode()
    except ValueError:
        return "bad"


def uid_len() -> int:
    return len(str(uuid.uuid4()))


def clock_moves() -> bool:
    t = time.monotonic()
    return time.monotonic() >= t


def noisy(n: int) -> int:
    logger.info("value %s of %d", n, n)
    logger.warning("warn", n=n)
    logger.debug("100%% sure")
    return n
