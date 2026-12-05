"""Lazy access to the translator core.

The CLI and the MCP server only ever talk to the core through `get_core()`, so the real
`python2rust.core` can replace the bundled stub without touching them.
"""

from __future__ import annotations

import importlib
from types import ModuleType

_core: ModuleType | None = None


def get_core() -> ModuleType:
    """Return `python2rust.core`, or the bundled stub when the core is not installed."""
    global _core
    if _core is None:
        try:
            _core = importlib.import_module("python2rust.core")
        except ModuleNotFoundError as exc:
            if exc.name != "python2rust.core":
                raise  # a real import error inside the core must not be hidden
            _core = importlib.import_module("python2rust._stub")
    return _core


def set_core(module: ModuleType | None) -> None:
    """Override the core (tests); `None` resets to automatic discovery."""
    global _core
    _core = module


def core_name() -> str:
    name = get_core().__name__
    return "stub" if name == "python2rust._stub" else name
