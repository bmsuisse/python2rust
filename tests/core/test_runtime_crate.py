"""The python2rust-rt crate: one source of truth, shipped as package data, with passing tests."""

from __future__ import annotations

import os
import subprocess
from importlib import resources
from pathlib import Path

import pytest
from conftest import ROOT

from python2rust.core import runtime_source


def test_single_source_of_truth() -> None:
    lib = (ROOT / "rt" / "src" / "lib.rs").read_text(encoding="utf-8")
    assert not (ROOT / "rt" / "src" / "lib.rs").is_symlink()
    assert '#[path = "../../src/python2rust/core/rt_lib.rs"]' in lib
    assert sorted(p.name for p in (ROOT / "rt" / "src").iterdir()) == ["lib.rs"]


def test_runtime_is_package_data() -> None:
    """rt_lib.rs lives inside the package directory, so any wheel that ships the package ships it."""
    resource = resources.files("python2rust.core").joinpath("rt_lib.rs")
    assert resource.is_file() and "pub fn floordiv" in resource.read_text(encoding="utf-8")
    assert runtime_source() == resource.read_text(encoding="utf-8")
    pkg = Path(str(resources.files("python2rust.core")))
    assert (pkg / "rt_lib.rs").is_file()
    pyproject = ROOT / "pyproject.toml"  # present once the CLI branch is merged
    if pyproject.exists():
        text = pyproject.read_text(encoding="utf-8")
        assert "exclude" not in text.split("[tool.uv.build-backend]")[-1].split("\n[")[0]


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
