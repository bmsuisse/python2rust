"""The per-machine secret behind the patch store and judge cache MACs."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from python2rust.verify import keystore


@pytest.fixture
def secret_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    p = tmp_path / "state" / "secret"
    monkeypatch.setenv("PYTHON2RUST_SECRET_FILE", str(p))
    return p


def test_mac_roundtrip_and_stability(secret_file: Path) -> None:
    tag = keystore.mac("patch", b"abc")
    assert len(tag) == 64 and int(tag, 16) >= 0
    assert keystore.mac("patch", b"abc") == tag
    assert keystore.verify_mac("patch", b"abc", tag)


def test_mac_binds_data_and_purpose(secret_file: Path) -> None:
    tag = keystore.mac("patch", b"abc")
    assert not keystore.verify_mac("patch", b"abd", tag)
    assert not keystore.verify_mac("judge", b"abc", tag)
    assert keystore.mac("judge", b"abc") != tag


@pytest.mark.parametrize("bad", [None, 3, b"x", "", "0" * 64, "zz"])
def test_verify_rejects_garbage_tags(secret_file: Path, bad: object) -> None:
    assert not keystore.verify_mac("patch", b"abc", bad)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_secret_is_created_0600_with_32_random_bytes(secret_file: Path) -> None:
    assert not secret_file.exists()
    keystore.mac("patch", b"x")
    assert stat.S_IMODE(secret_file.stat().st_mode) == 0o600
    assert len(secret_file.read_bytes()) == 32
    assert not [p for p in secret_file.parent.iterdir() if p != secret_file]  # no temp left over


def test_secret_persists_and_differs_between_machines(
    secret_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tag = keystore.mac("patch", b"x")
    first = secret_file.read_bytes()
    keystore.mac("patch", b"y")
    assert secret_file.read_bytes() == first  # not rewritten
    monkeypatch.setenv("PYTHON2RUST_SECRET_FILE", str(tmp_path / "other" / "secret"))
    assert keystore.mac("patch", b"x") != tag
    assert not keystore.verify_mac("patch", b"x", tag)


def test_short_or_corrupt_secret_is_replaced(secret_file: Path) -> None:
    secret_file.parent.mkdir(parents=True)
    secret_file.write_bytes(b"short")
    tag = keystore.mac("patch", b"x")
    assert len(secret_file.read_bytes()) == 32
    assert keystore.verify_mac("patch", b"x", tag)


def test_default_location_follows_xdg_cache_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PYTHON2RUST_SECRET_FILE", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert keystore.secret_path() == tmp_path / "python2rust" / "secret"
    keystore.mac("patch", b"x")
    assert os.path.exists(tmp_path / "python2rust" / "secret")
