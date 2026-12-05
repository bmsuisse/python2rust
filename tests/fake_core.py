"""A scripted core for in-process tests: deterministic output, independent of the real translator."""

from __future__ import annotations

import types
from typing import Any

from python2rust import _stub

TODO_SRC = "def risky(x: int) -> int:\n    return hashlib_thing(x)\n"


def make_core() -> Any:
    mod: Any = types.ModuleType("fake_core")
    mod.DIAGNOSTIC_CODES = {"PY2RS001": "unsupported construct", "PY2RS900": "made-up code"}
    mod.load_config = lambda path: _stub.Config(path)

    def translate_source(source, path="<string>", config=None):
        mod.seen_configs.append(config)
        if "CRASH" in source:
            raise RuntimeError("boom")
        if "TODO" not in source:
            return _stub.TranslateResult(
                "pub fn ok() {}\n", (), (), {"functions_total": 1, "functions_clean": 1}
            )
        diags = (
            _stub.Diagnostic("PY2RS001", "warning", "late", path, 9, 1, "x", "hint-late"),
            _stub.Diagnostic("PY2RS001", "warning", "early", path, 2, 1, "x", "hint-early"),
        )
        todos = (
            _stub.Todo(
                "T2", "PY2RS001", path, 9, "late()", "ctx2", 20, "kind-b", True, "uses crypto"
            ),
            _stub.Todo("T1", "PY2RS001", path, 2, "early()", "ctx1", 5, "kind-a", False, None),
        )
        stats = {
            "functions_total": 3,
            "functions_clean": 1,
            "models_total": 0,
            "models_clean": 0,
            "todo_count": 2,
        }
        return _stub.TranslateResult("fn a() {}\n", diags, todos, stats)

    mod.seen_configs = []
    mod.translate_source = translate_source
    return mod
