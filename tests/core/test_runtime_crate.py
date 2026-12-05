"""The python2rust-rt crate: its own unit tests pass, and the Python package ships the same source."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from conftest import ROOT

from python2rust.core import runtime_source


def test_runtime_source_is_the_crate_source() -> None:
    assert runtime_source() == (ROOT / "rt" / "src" / "lib.rs").read_text(encoding="utf-8")


@pytest.mark.rustc
def test_cargo_test_passes(tmp_path: Path, target_dir: Path) -> None:
    env = {**os.environ, "CARGO_TARGET_DIR": str(target_dir)}
    done = subprocess.run(
        ["cargo", "test", "--quiet"],
        cwd=ROOT / "rt",
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout[-1500:] + done.stderr[-1500:]
    assert "test result: ok" in done.stdout
