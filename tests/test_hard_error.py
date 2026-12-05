"""A missing translator core is a hard error; the stub only runs when explicitly allowed."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys

import pytest

from python2rust import _core
from python2rust.errors import InternalError

core_installed = importlib.util.find_spec("python2rust.core") is not None


@pytest.fixture
def no_core(monkeypatch):
    """Simulate a wheel without python2rust.core, with the stub NOT allowed."""
    monkeypatch.setitem(sys.modules, "python2rust.core", None)
    monkeypatch.delenv(_core.ALLOW_STUB_ENV, raising=False)
    _core.set_core(None)
    yield
    _core.set_core(None)


def test_missing_core_raises_missing_core(no_core):
    with pytest.raises(InternalError) as exc:
        _core.get_core()
    assert exc.value.kind == "missing_core" and "python2rust.core" in str(exc.value)


def test_stub_only_with_the_env_var(no_core, monkeypatch):
    monkeypatch.setenv(_core.ALLOW_STUB_ENV, "1")
    assert _core.core_name() == "stub"
    monkeypatch.setenv(_core.ALLOW_STUB_ENV, "yes")  # only the exact value 1 counts
    _core.set_core(None)
    with pytest.raises(InternalError):
        _core.get_core()


def test_doctor_reports_the_missing_core_as_a_failure(no_core):
    from python2rust import doctor

    doc, code = doctor.doctor_doc()
    core = next(c for c in doc["checks"] if c["name"] == "core")
    assert core["status"] == "fail" and core["required"] and code == 1


@pytest.mark.skipif(core_installed, reason="the real core is installed; the stub is never used")
def test_cli_exits_3_with_json_error_and_no_silent_fallback(tmp_path, schema_check):
    src = tmp_path / "a.py"
    src.write_text("X: int = 1\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "PYTHON2RUST_ALLOW_STUB"}
    for cmd in (["translate", str(src)], ["coverage", str(src)], ["verify", str(src)], ["mcp"]):
        p = subprocess.run(
            [sys.executable, "-m", "python2rust", *cmd, "--json"],
            capture_output=True, text=True, env=env,
        )  # fmt: skip
        assert p.returncode == 3, cmd
        doc = json.loads(p.stdout)
        assert doc["ok"] is False and doc["error"]["kind"] == "missing_core"
        schema_check("error", doc)
