"""A per-machine secret and keyed MACs over it.

Records kept inside a project directory (the patch store, the judge cache) carry a plain sha256
that anyone who can edit the file can recompute. A MAC keyed by a secret that lives outside the
project cannot be recomputed by an edit to the project, and a store copied from another machine
does not verify. The secret is 32 random bytes in `$XDG_CACHE_HOME/python2rust/secret` (or
`~/.cache/python2rust/secret`), mode 0600, created atomically on first use.
`PYTHON2RUST_SECRET_FILE` names another file (tests, CI).
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import os
import secrets
import threading
from pathlib import Path

_LOCK = threading.Lock()
_SIZE = 32


def secret_path() -> Path:
    override = os.environ.get("PYTHON2RUST_SECRET_FILE")
    if override:
        return Path(override)
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return cache / "python2rust" / "secret"


def _read(path: Path) -> bytes | None:
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None
    return data if len(data) >= _SIZE else None


def _secret() -> bytes:
    path = secret_path()
    with _LOCK:
        found = _read(path)
        if found is not None:
            return found
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(secrets.token_bytes(_SIZE))
            if (
                path.exists()
            ):  # a truncated secret is not a key: replace it (old tags stop verifying)
                os.replace(tmp, path)
            else:
                with contextlib.suppress(FileExistsError):
                    os.link(tmp, path)  # fails when another process won the race: keep theirs
        finally:
            tmp.unlink(missing_ok=True)
        found = _read(path)
        if found is None:
            raise OSError(f"could not create the python2rust secret at {path}")
        return found


def mac(purpose: str, data: bytes) -> str:
    """Hex HMAC-SHA256 of `data`, domain-separated by `purpose`, keyed by the machine secret."""
    key = hmac.new(_secret(), b"python2rust/" + purpose.encode(), hashlib.sha256).digest()
    return hmac.new(key, data, hashlib.sha256).hexdigest()


def verify_mac(purpose: str, data: bytes, tag: object) -> bool:
    """True when `tag` is `mac(purpose, data)`; constant-time, False for anything not a str."""
    return isinstance(tag, str) and hmac.compare_digest(mac(purpose, data), tag)
