"""`verify --level equiv` translates with `builtin_errors = "always"`: built-in errors compare by kind.

Without it `int(s)` and `xs[i]` panic in Rust where Python raises ValueError / IndexError, and the
rung could only say "result vs exception". Real core, real cargo, real Python; synthetic module.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("python2rust.core") is None or shutil.which("cargo") is None,
    reason="needs the real translator core and cargo",
)

SOURCE = """
def parse(s: str) -> int:
    return int(s)


def at(xs: list[int], i: int) -> int:
    return xs[i]


def lookup(d: dict[str, int], key: str) -> int:
    return d[key]


def safe_div(a: int, b: int) -> int:
    return a // b
"""


def verify(tmp_path: Path, target_dir: str, *, source: str = SOURCE) -> dict[str, Any]:
    (tmp_path / "m.py").write_text(source, encoding="utf-8")
    (tmp_path / "python2rust.toml").write_text(
        '[equivalence]\nbigint = "report"\n', encoding="utf-8"
    )
    proc = subprocess.run(
        [sys.executable, "-m", "python2rust", "verify", "m.py", "--level", "equiv", "--run-python",
         "--equiv-inputs", "25", "--json", "-q", "--config", "python2rust.toml", "--project", "."],
        capture_output=True, text=True, timeout=900, cwd=tmp_path,
        env={**os.environ, "PYTHON2RUST_NO_DEFAULT_DEPS": "1", "PYTHON2RUST_TARGET_DIR": target_dir},
    )  # fmt: skip
    assert proc.stdout, proc.stderr
    return json.loads(proc.stdout)


def test_builtin_errors_are_results_compared_by_kind(tmp_path, target_dir):
    doc = verify(tmp_path, target_dir)
    fns = {f["function"]: f for f in doc["files"][0]["functions"] if f["kind"] == "function"}
    got = {n: (f.get("equiv"), f.get("equiv_reason")) for n, f in fns.items()}
    # ValueError / IndexError / KeyError by kind; with the default translation each of these is
    # a Rust panic against a Python exception: `failed`, result-vs-exception
    for name in ("parse", "at", "lookup", "safe_div"):
        assert got[name][0] == "passed", got
        assert fns[name]["equiv_inputs"] > 0
