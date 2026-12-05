"""`constructs`: which Python constructs the translator handles, as reported by the core.

The core owns this truth: it exports `CONSTRUCTS`, rows of `{id, name, status, phase, codes}`
generated from its own lowering tables, so the list cannot drift from what the translator does.
python2rust makes no support claims of its own and passes the rows through unchanged.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from python2rust._core import get_core
from python2rust.cli.ops import envelope


def constructs_doc() -> dict[str, Any]:
    return envelope("constructs", constructs=[dict(r) for r in get_core().CONSTRUCTS])


def constructs_text(doc: dict[str, Any]) -> str:
    rows = doc["constructs"]
    w = max((len(r["id"]) for r in rows), default=0)
    lines = [
        f"{r['id']:<{w}}  {r['status']:<9} {r['phase']:<4} {r['name']}"
        + (f"  [{', '.join(r['codes'])}]" if r["codes"] else "")
        for r in rows
    ]
    counts = Counter(r["status"] for r in rows)
    lines += ["", ", ".join(f"{n} {s}" for s, n in sorted(counts.items()))]
    return "\n".join(lines) + "\n"
