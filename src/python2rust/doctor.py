"""`doctor`: is this machine ready to run python2rust?"""

from __future__ import annotations

import importlib.util
import sys
from typing import Any

from python2rust._core import core_name
from python2rust.check import ToolError, tool_version
from python2rust.errors import EXIT_FINDINGS, EXIT_OK, InternalError
from python2rust.ops import envelope, load_config


def _check(name: str, status: str, detail: str, required: bool = False) -> dict[str, Any]:
    return {"name": name, "status": status, "detail": detail, "required": required}


def doctor_doc(config_path: str | None = None) -> tuple[dict[str, Any], int]:
    checks = []
    v = sys.version_info
    checks.append(
        _check(
            "python",
            "ok" if v >= (3, 14) else "fail",
            f"{v.major}.{v.minor}.{v.micro}"
            + ("" if v >= (3, 14) else " (python2rust needs >= 3.14)"),
            required=True,
        )
    )
    try:
        core = core_name()
        checks.append(
            _check(
                "core",
                "ok" if core != "stub" else "warn",
                core
                if core != "stub"
                else "TEST STUB in use (PYTHON2RUST_ALLOW_STUB=1), not a translator",
                required=True,
            )
        )
    except InternalError as exc:
        checks.append(_check("core", "fail", str(exc), required=True))
    for tool, why in (
        ("rustfmt", "formats and parse-checks the Rust"),
        ("cargo", "needed by `check` and `verify`"),
    ):
        try:
            version = tool_version(tool)
        except ToolError as exc:
            checks.append(_check(tool, "warn", f"found on PATH but failed to run: {exc}"))
            continue
        checks.append(
            _check(tool, "ok" if version else "warn", version or f"not found on PATH ({why})")
        )
    mcp = importlib.util.find_spec("mcp") is not None
    checks.append(
        _check(
            "mcp-sdk",
            "ok" if mcp else "warn",
            "installed" if mcp else "missing: pip install 'python2rust[mcp]'",
        )
    )
    if config_path is not None:
        try:
            load_config(config_path)
            checks.append(_check("config", "ok", config_path, required=True))
        except Exception as exc:
            checks.append(_check("config", "fail", str(exc), required=True))
    ok = all(c["status"] != "fail" for c in checks)
    return envelope("doctor", ok=ok, checks=checks), EXIT_OK if ok else EXIT_FINDINGS
