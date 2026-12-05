"""Whole programs: translate, build with cargo, run, and diff stdout with CPython.

Each program in tests/data/programs ends with a module-level call that runs it. The Rust side calls
`py2rs_module_init()` when the translation has one (the import-time statements), else `main()`.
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
KNOWN_FAILING: dict[str, str] = {
    "r3_n01_order": "S3",
    "r3_n05_closures": "S4 comprehension lambdas",
    "r3_n07_exc": "S2/other",
    "r3_n08_globals": "S4 module list mutation",
    "r3_n09_reassign": "S4 reassigned module value",
    "r3_n10_lazy": "S3",
    "r3_n11_modloop": "S4 module loop",
    "r3_n14_latebind": "S4",
    "r3_n15_keyerr": "S2",
    "r3_n15b_keyerr": "S2",
    "r3_n18b_alias": "S1a",
    "r3_n19_container_alias": "S1a",
    "r3_n20_loop_mut": "S1b",
    "r3_n21_stub_unreached": "S5",
    "r3_n22_custom_exc_init": "S4 taint",
    "r3_p01_models": "other",
    "r3_p05_wire": "S4 wire name",
    "r3_p06_schema": "other",
}


def entry_points(rust: str) -> list[tuple[str, bool]]:
    """The calls that run the translated program (name, is async), in order."""
    names = ("py2rs_module_init", "py2rs_main_block")
    found = [(n, bool(m[1])) for n in names if (m := re.search(rf"pub (async )?fn {n}\(\)", rust))]
    return found or [("main", bool(re.search(r"pub async fn main\(\)", rust)))]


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
