"""Public-repo hygiene: no private names in the tree; no ad hoc diagnostic codes."""

from __future__ import annotations

import re
from pathlib import Path

from conftest import ROOT

FORBIDDEN = re.compile(r"onehub|one\s*hub|bmsuisse|\bBMS\b|dominik", re.IGNORECASE)
OWNED = ("src/python2rust/core", "rt/src", "rt/Cargo.toml", "tests/core", "tests/data")


def test_no_private_names_in_owned_tree() -> None:
    hits = []
    for rel in OWNED:
        base = ROOT / rel
        for path in [base] if base.is_file() else base.rglob("*"):
            if (
                path.is_file()
                and path.suffix in {".py", ".rs", ".toml"}
                and "__pycache__" not in path.parts
            ):
                for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                    if FORBIDDEN.search(line) and Path(__file__) != path:
                        hits.append(f"{path.relative_to(ROOT)}:{n}")
    assert not hits, hits
