"""A missing translator core is a hard error (exit 3); nothing stands in for it."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from python2rust import _core
from python2rust.errors import InternalError


@pytest.fixture
def no_core(monkeypatch):
    """Simulate a wheel without python2rust.core."""
    monkeypatch.setitem(sys.modules, "python2rust.core", None)
    _core.set_core(None)
    yield
    _core.set_core(None)


def test_missing_core_raises_missing_core(no_core):
    with pytest.raises(InternalError) as exc:
        _core.get_core()
    assert exc.value.kind == "missing_core" and "python2rust.core" in str(exc.value)


def test_the_package_ships_no_stand_in_core():
    import importlib.util

    assert importlib.util.find_spec("python2rust._stub") is None


def test_doctor_reports_the_missing_core_as_a_failure(no_core):
    from python2rust.cli import doctor

    doc, code = doctor.doctor_doc()
    core = next(c for c in doc["checks"] if c["name"] == "core")
    assert core["status"] == "fail" and core["required"] and code == 1


def test_cli_exits_3_with_json_error_and_no_silent_fallback(tmp_path, schema_check):
    src = tmp_path / "a.py"
    src.write_text("X: int = 1\n", encoding="utf-8")
    # `sys.modules[name] = None` makes `import name` fail exactly like a wheel without the core
    boot = "import sys; sys.modules['python2rust.core'] = None; from python2rust.cli.main import main; sys.exit(main())"
    for cmd in (["translate", str(src)], ["coverage", str(src)], ["verify", str(src)], ["mcp"]):
        p = subprocess.run(
            [sys.executable, "-c", boot, *cmd, "--json"], capture_output=True, text=True
        )
        assert p.returncode == 3, cmd
        doc = json.loads(p.stdout)
        assert doc["ok"] is False and doc["error"]["kind"] == "missing_core"
        schema_check("error", doc)
