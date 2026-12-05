"""Whole programs: translate, build with cargo, run, and diff stdout with CPython.

Each program in tests/data/programs ends with a module-level call that runs it. The Rust side calls
`py2rs_module_init()` when the translation has one (the import-time statements), else `main()`.
Programs listed in KNOWN_FAILING are expected to differ until their fix lands (strict xfail).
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

PROGRAMS = DATA / "programs"
# program -> the review item whose fix makes it match (strict xfail until then)
KNOWN_FAILING: dict[str, str] = {
    "08_multiple_of": "1 float multiple_of",
    "09_model_setattr": "6 attribute assignment needs let mut",
    "10_setattr_variants": "6 attribute assignment needs let mut",
    "11_dump": "2 int-ness of numbers",
    "12_mixed_literal": "2 int-ness of numbers",
    "13_int_as_float": "2/7 int stored as float",
    "13b_int_as_float_silent": "2 int stored as float",
    "15_decorator": "8 skipped decorators",
    "20_exc": "3 exception texts",
    "21_async": "7 held coroutines",
    "23_array_as_model": "4 models reject arrays",
}
# Programs that may stay untranslated, but then loudly: the TODO is reached when it runs.
LOUD = {
    "14_unmapped",
    "15_decorator",
    "17_validator",
    "18_validator_construct",
    "19_inherited_validator",
}


def entry_point(rust: str) -> tuple[str, bool]:
    """The call that runs the translated program, and whether it is async."""
    for name in ("py2rs_module_init", "main"):
        found = re.search(rf"pub (async )?fn {name}\(\)", rust)
        if found:
            return name, bool(found[1])
    raise AssertionError("no entry point")


def run_rust(name: str, rust: str, work: Path, target: Path) -> tuple[list[str], str]:
    entry, is_async = entry_point(rust)
    call = f"m::{entry}()" + (".await" if is_async else "")
    if re.search(rf"pub (async )?fn {entry}\(\)\s*->", rust):
        call = f'{{ if let Err(e) = {call} {{ println!("ERR {{:?}}", e); }} }}'
    else:
        call += ";"
    main_rs = "#[allow(unused)] mod m;\n" + (
        f'#[tokio::main(flavor = "current_thread")] async fn main() {{ {call} }}\n'
        if is_async
        else f"fn main() {{ {call} }}\n"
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
    assert done.returncode == 0 or "panicked" in done.stderr, (
        f"{name}: cargo failed:\n{done.stderr[-2500:]}"
    )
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
    expected = run_python(path)
    got, stderr = run_rust(path.stem, result.rust, tmp_path_factory.mktemp(path.stem), target_dir)
    if got == expected:
        return
    assert path.stem in LOUD and result.todos, f"differs silently: {got} != {expected}"
    assert "python2rust t" in stderr, "the TODO must be on the executed path"
