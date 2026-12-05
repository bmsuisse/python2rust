"""Shared fixtures: translation helpers, golden update switch and the scratch-crate cache."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(Path(__file__).parent)]

from python2rust.core import Config  # noqa: E402

DATA = ROOT / "tests" / "data"
UPDATE = os.environ.get("PY2RS_UPDATE_GOLDEN") == "1"


def config_for(stem: str) -> Config:
    """Golden files named schema_* are translated with utoipa schemas on."""
    if stem.startswith("schema_"):
        return Config(schema="utoipa", query_models=("ListQuery",))
    return Config()


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "rustc: needs cargo/rustc (skipped when missing)")


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    from rustcheck import have_cargo

    if have_cargo():
        return
    skip = pytest.mark.skip(reason="cargo/rustc not installed")
    for item in items:
        if "rustc" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(scope="session")
def target_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One cargo target dir for the whole session (dependencies compile once)."""
    return Path(os.environ.get("CARGO_TARGET_DIR") or tmp_path_factory.mktemp("cargo-target"))


@pytest.fixture(scope="session")
def have_rustfmt() -> bool:
    return shutil.which("rustfmt") is not None
