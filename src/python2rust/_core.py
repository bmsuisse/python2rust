"""Lazy access to the translator core.

The CLI and the MCP server only ever talk to the core through `get_core()`. A missing
`python2rust.core` is a hard error (exit 3): silently translating with a placeholder would produce
output that looks like a translation and is not. The bundled stub is for tests only and is used
solely when `PYTHON2RUST_ALLOW_STUB=1`.
"""

from __future__ import annotations

import importlib
import os
from types import ModuleType

from python2rust.errors import InternalError

ALLOW_STUB_ENV = "PYTHON2RUST_ALLOW_STUB"

_core: ModuleType | None = None


def get_core() -> ModuleType:
    """Return `python2rust.core`; raise InternalError(kind="missing_core") if it is absent."""
    global _core
    if _core is None:
        try:
            _core = importlib.import_module("python2rust.core")
        except ModuleNotFoundError as exc:
            if exc.name != "python2rust.core":
                raise  # a real import error inside the core must not be hidden
            if os.environ.get(ALLOW_STUB_ENV) != "1":
                raise InternalError(
                    "the translator core (python2rust.core) is not installed, so there is "
                    "nothing to translate with; reinstall python2rust from a complete wheel "
                    f"(the test stub is only enabled with {ALLOW_STUB_ENV}=1)",
                    kind="missing_core",
                ) from None
            try:
                _core = importlib.import_module("python2rust._stub")
            except ModuleNotFoundError:  # wheels do not contain the stub
                raise InternalError(
                    f"{ALLOW_STUB_ENV}=1 is set but this installation has no test stub (it is "
                    "not part of the wheel) and no translator core",
                    kind="missing_core",
                ) from None
    return _core


def set_core(module: ModuleType | None) -> None:
    """Override the core (tests); `None` resets to automatic discovery."""
    global _core
    _core = module


def core_name() -> str:
    """Name of the active core ("stub" for the test stub); raises like get_core()."""
    name = get_core().__name__
    return "stub" if name == "python2rust._stub" else name
