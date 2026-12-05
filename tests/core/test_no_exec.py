"""Security property: translating never runs, imports, evals or compiles anything from the input."""

from __future__ import annotations

import builtins
import re
import sys
from pathlib import Path
from typing import Any

import pytest

from conftest import ROOT
from python2rust.core import Config, translate_source

HOSTILE = """
import definitely_missing_module_xyz
import os, sys
print("PWNED: top-level print")
open("pwned_write.txt", "w").write("x")
sys.exit(3)
__import__("definitely_missing_module_xyz2")
big = [0] * (10**12)
os.system("touch pwned_system.txt")
exec("open('pwned_exec.txt', 'w').write('x')")
eval("__import__('os').system('touch pwned_eval.txt')")
__builtins__.__dict__["print"]("tricks")
x = (lambda: print("lambda ran"))()


def deco(f):
    print("decorator ran")
    return f


@deco
@(lambda f: print("expr decorator ran") or f)
def annotated(a: print("annotation ran") = open("pwned_default.txt", "w"), *args: "__import__('os').system('touch pwned_str_ann.txt')") -> "exec('1')":
    return 1


class Meta(type):
    def __new__(mcs, *a):
        print("metaclass ran")
        return super().__new__(mcs, *a)


class Victim(metaclass=Meta):
    attr = open("pwned_class_body.txt", "w")
    def __init_subclass__(cls):
        print("init_subclass ran")


assert False, "assertion ran"
1 / 0
while True:
    pass
"""


def test_translation_has_no_side_effects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    calls: list[str] = []

    def boom(name: str):
        def inner(*a: object, **k: object) -> None:
            calls.append(name)
            raise AssertionError(f"translator called {name}")

        return inner

    real_import = builtins.__import__

    def watching_import(name: str, *a: Any, **k: Any):
        if "definitely_missing" in name:
            calls.append(f"import {name}")
        return real_import(name, *a, **k)

    real_exec, real_eval = builtins.exec, builtins.eval

    def watching(name: str, real):
        def inner(source, *a: object, **k: object):
            if isinstance(
                source, str | bytes
            ):  # code objects come from the import system (stdlib), not from input
                calls.append(name)
                raise AssertionError(f"translator evaluated text with {name}")
            return real(source, *a, **k)

        return inner

    for name in ("print", "open"):
        monkeypatch.setattr(builtins, name, boom(name))
    monkeypatch.setattr(builtins, "exec", watching("exec", real_exec))
    monkeypatch.setattr(builtins, "eval", watching("eval", real_eval))
    monkeypatch.setattr(sys, "exit", boom("sys.exit"))
    monkeypatch.setattr(builtins, "__import__", watching_import)
    modules_before = set(sys.modules)
    result = translate_source(HOSTILE, "hostile.py", Config(format=False))
    monkeypatch.undo()
    assert not calls
    assert not list(tmp_path.iterdir()), "translation created files"
    assert not {m for m in set(sys.modules) - modules_before if "definitely_missing" in m}
    assert result.rust and not any(d.code == "PY2RS001" for d in result.diagnostics)


FORBIDDEN_CALLS = re.compile(
    r"(?<![\w.])(exec|eval|compile|__import__)\(|importlib\.import_module|runpy|\bpickle\b|\bmarshal\b"
)


def test_core_source_never_executes_input() -> None:
    """Static guard: no exec/eval/compile/__import__ anywhere in the core; subprocess only runs rustfmt."""
    hits = []
    for path in (ROOT / "src" / "python2rust" / "core").rglob("*.py"):
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if FORBIDDEN_CALLS.search(line) and not line.lstrip().startswith("#"):
                hits.append(f"{path.name}:{n}: {line.strip()}")
    assert not hits, hits
    users = {
        p.name
        for p in (ROOT / "src" / "python2rust" / "core").rglob("*.py")
        if "subprocess" in p.read_text(encoding="utf-8")
    }
    assert users == {"translate.py"}


def test_string_annotations_are_parsed_not_evaluated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    src = "def f(a: \"__import__('os').system('touch pwned.txt')\") -> int:\n    return 1\n"
    translate_source(src, "s.py", Config(format=False))
    assert not list(tmp_path.iterdir())
