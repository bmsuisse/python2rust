"""Shared helpers. All inputs are tiny synthetic Python; nothing here depends on a real project."""

from __future__ import annotations

import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jsonschema
import pytest

# Every CLI run happens in this scratch directory, so a default --project never pollutes the repo.
SCRATCH_CWD = tempfile.mkdtemp(prefix="python2rust-tests-")
atexit.register(shutil.rmtree, SCRATCH_CWD, ignore_errors=True)
# One cache dir for the whole session: the materialised python2rust-rt crate lives in it and one
# cargo target dir is shared by every cargo-running test, so dependencies compile once and
# ~/.cache is never touched.
CACHE_HOME = tempfile.mkdtemp(prefix="python2rust-tests-cache-")
atexit.register(shutil.rmtree, CACHE_HOME, ignore_errors=True)
os.environ["XDG_CACHE_HOME"] = CACHE_HOME
SHARED_TARGET = str(Path(CACHE_HOME) / "target")
os.environ["PYTHON2RUST_TARGET_DIR"] = SHARED_TARGET

CLEAN = "X: int = 1\n\n\ndef add(a: int, b: int) -> int:\n    return a + b\n"
# getattr with a computed name has no static Rust form: always a TODO, in any core version.
DYNAMIC = "def get(o, name: str):\n    return getattr(o, name)\n"


@dataclass
class Run:
    code: int
    out: str
    err: str

    @property
    def json(self) -> Any:
        return json.loads(self.out)  # whole stdout must be exactly one JSON document


def run_cli(*args: str, input: str | None = None, env: dict[str, str] | None = None) -> Run:
    proc = subprocess.run(
        [sys.executable, "-m", "python2rust", *args],
        input=input,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=SCRATCH_CWD,
        timeout=120,
    )
    return Run(proc.returncode, proc.stdout, proc.stderr)


@pytest.fixture(scope="session")
def target_dir() -> str:
    """The cargo target dir shared by every cargo-running test (also the CLI's, via the env)."""
    return SHARED_TARGET


@pytest.fixture
def cli():
    return run_cli


@pytest.fixture
def schema_check(cli):
    """Validate a document against the schema the CLI itself publishes."""

    def check(name: str, doc: Any) -> None:
        schema = cli("schema", name).json
        jsonschema.Draft202012Validator.check_schema(schema)
        jsonschema.validate(doc, schema)

    return check


@pytest.fixture
def clean_py(tmp_path: Path) -> Path:
    p = tmp_path / "clean.py"
    p.write_text(CLEAN, encoding="utf-8")
    return p


@pytest.fixture
def dynamic_py(tmp_path: Path) -> Path:
    p = tmp_path / "dynamic.py"
    p.write_text(DYNAMIC, encoding="utf-8")
    return p
