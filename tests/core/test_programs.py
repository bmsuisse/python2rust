"""Whole programs: translate, build with cargo, run, and diff stdout with CPython.

Each program in tests/data/programs ends with a module-level call that runs it. The Rust side calls
`py2rs_main()` (import-time code, then the main guard) when the translation has one, else `main()`.
A program may differ from CPython only if the translation says so: a TODO that the run reaches,
or drift that keeps its items out of the clean counts. KNOWN_FAILING programs are strict xfails
until their fix lands.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import DATA
from rustcheck import CARGO_TOML, rt_dep

from python2rust.core import translate_source
from python2rust.core.diagnostics import UNENFORCED

PROGRAMS = DATA / "programs"
# program -> the review item whose fix makes it match (strict xfail until then)
KNOWN_FAILING: dict[str, str] = {}


class CompileFailure(Exception):
    """The generated crate does not compile (allowed only when the translation says why)."""


def entry_points(rust: str) -> list[tuple[str, bool]]:
    """The call that runs the translated program (name, is async): `py2rs_main()` when the module
    has import-time code or a main guard, else `main()`."""
    found = re.search(r"pub (async )?fn py2rs_main\(\)", rust)
    if found:
        return [("py2rs_main", bool(found[1]))]
    return [("main", bool(re.search(r"pub async fn main\(\)", rust)))]


def run_rust(name: str, rust: str, work: Path, target: Path) -> tuple[list[str], str]:
    calls = entry_points(rust)
    is_async = any(a for _, a in calls)
    fallible = {n for n, _ in calls if re.search(rf"fn {n}\(\)\s*->", rust)}
    steps = " ".join(
        f'if let Err(e) = m::{n}(){".await" if a else ""} {{ println!("ERR {{e:?}}"); }}'
        if n in fallible
        else f"m::{n}(){'.await' if a else ''};"
        for n, a in calls
    )
    main_rs = "#[allow(unused)] mod m;\n" + (
        f'#[tokio::main(flavor = "current_thread")] async fn main() {{ {steps} }}\n'
        if is_async
        else f"fn main() {{ {steps} }}\n"
    )
    (work / "src").mkdir(parents=True, exist_ok=True)
    manifest = CARGO_TOML.format(rt_dep=rt_dep()).replace(
        'tokio = { version = "1", features = ["rt", "time"] }',
        'tokio = { version = "1", features = ["rt", "time", "macros"] }',
    )
    (work / "Cargo.toml").write_text(manifest)
    (work / "src" / "m.rs").write_text(rust)
    (work / "src" / "main.rs").write_text(main_rs)
    done = subprocess.run(
        ["cargo", "run", "--quiet", "--color=never"],
        cwd=work,
        env={**os.environ, "CARGO_TARGET_DIR": str(target)},
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0 and "panicked" not in done.stderr:
        raise CompileFailure(done.stderr)
    return done.stdout.splitlines(), done.stderr


def run_python(path: Path) -> list[str]:
    done = subprocess.run(
        [sys.executable, "-I", str(path)], capture_output=True, text=True, check=False
    )
    return done.stdout.splitlines()


@pytest.mark.rustc
@pytest.mark.parametrize("path", sorted(PROGRAMS.glob("*.py")), ids=lambda p: p.stem)
def test_program_matches_cpython(
    path: Path, target_dir: Path, tmp_path_factory, request: pytest.FixtureRequest
) -> None:
    pytest.importorskip("pydantic")
    if path.stem in KNOWN_FAILING:
        request.applymarker(pytest.mark.xfail(reason=KNOWN_FAILING[path.stem], strict=True))
    result = translate_source(path.read_text(encoding="utf-8"), path.name)
    if not re.search(r"pub (async )?fn (py2rs_main|main)\(\)", result.rust):
        return  # a library module: test_compile compiles it
    expected = run_python(path)
    try:
        got, stderr = run_rust(
            path.stem, result.rust, tmp_path_factory.mktemp(path.stem), target_dir
        )
    except CompileFailure as failure:
        # test_compile pins WHICH items may fail; here the translation must at least admit it
        assert result.todos or result.not_clean, f"clean output does not compile:\n{failure}"
        return
    if got == expected:
        return
    if result.todos:  # untranslated on purpose: it must be reached when the program runs
        assert "python2rust t" in stderr, "the TODO must be on the executed path"
        declared = any(d.code in UNENFORCED for d in result.diagnostics)
        assert declared or got == expected[: len(got)], f"output before the TODO differs: {got}"
        return
    stats = result.stats
    clean = stats["functions_clean"] + stats["models_clean"]
    assert clean < stats["functions_total"] + stats["models_total"], (
        f"differs silently and counted clean: {got} != {expected}"
    )
