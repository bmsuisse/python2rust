"""python2rust core: a typed-Python to Rust translator (stdlib `ast` frontend, typed Rust IR, emitter)."""

from .config import Config, load_config
from .constructs import CONSTRUCTS, Construct
from .crates import CrateSpec, render_dependencies
from .diagnostics import DIAGNOSTIC_CODES, Diagnostic, Todo
from .project import ModuleInfo, ProjectResult, translate_project
from .schema import render_api_docs
from .tests import TestEntry
from .translate import (
    DriftEntry,
    TranslateResult,
    format_rust,
    runtime_source,
    translate_source,
)

__all__ = [
    "CONSTRUCTS",
    "DIAGNOSTIC_CODES",
    "Config",
    "Construct",
    "CrateSpec",
    "Diagnostic",
    "DriftEntry",
    "ModuleInfo",
    "ProjectResult",
    "TestEntry",
    "Todo",
    "TranslateResult",
    "format_rust",
    "load_config",
    "render_api_docs",
    "render_dependencies",
    "runtime_source",
    "translate_project",
    "translate_source",
]
