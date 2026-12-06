"""The CLI's review floor: areas that always need a human, whatever the core's patterns say.

`apply` never accepts a judged-only equivalence pass on `needs_review` code, so what gets flagged is a
safety property of the CLI. The core flags through its configurable `review_patterns`; this floor adds
crypto, subprocesses, file writes and permissions. It only ever adds flags, it never removes one.
"""

from __future__ import annotations

import re
from typing import Any

FLOOR: tuple[tuple[str, str], ...] = (
    ("crypto", r"\b(hashlib|hmac|secrets|cryptography|fernet|jwt|bcrypt)\b"),
    ("subprocess", r"\b(subprocess|os\.system|os\.popen|os\.exec\w*|os\.spawn\w*)\b"),
    (
        "file writes",
        r"""\bopen\([^)]*,\s*(?:mode\s*=\s*)?['"][rbt+]*[wax+]|\.write_(?:text|bytes)\(|\bshutil\.|"""
        r"""\bos\.(?:remove|unlink|rmdir|rename|replace|makedirs|mkdir|truncate)\b|\.unlink\(""",
    ),
    (
        "permissions",
        r"(?i)\b(chmod|chown|is_admin|grant|revoke|authorize\w*|owner_oid|caller_proof|csrf|redirect_uri|sec_fetch)\b|\b\w*permission\w*",
    ),
)


def apply_floor(todo: dict[str, Any]) -> dict[str, Any]:
    """`todo` with `needs_review` set when its Python touches a floor area."""
    if todo.get("needs_review"):
        return todo
    snippet = todo.get("python_snippet", "")
    areas = [name for name, pattern in FLOOR if re.search(pattern, snippet)]
    if not areas:
        return todo
    reason = f"review floor: touches {', '.join(areas)}"
    return {**todo, "needs_review": True, "review_reason": reason}
