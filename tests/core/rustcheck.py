"""Compile check helper: build a scratch crate from translated modules and run `cargo check`."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CARGO_TOML = """[package]
name = "scratch"
version = "0.0.0"
edition = "2024"

[dependencies]
serde = {{ version = "1", features = ["derive"] }}
serde_json = {{ version = "1", features = ["preserve_order"] }}
indexmap = {{ version = "2", features = ["serde"] }}
utoipa = {{ version = "5", features = ["uuid", "chrono", "indexmap"] }}
chrono = {{ version = "0.4", features = ["serde"] }}
uuid = {{ version = "1", features = ["serde", "v4"] }}
tokio = {{ version = "1", features = ["rt", "time", "sync", "macros"] }}
{rt_dep}"""


def rt_dep() -> str:
    """The runtime crate with every optional feature (CI compiles them all once) plus tracing."""
    path = (REPO / "rt").as_posix()
    return f'python2rust-rt = {{ path = "{path}", features = ["all"] }}\ntracing = "0.1"\n'


ERROR = re.compile(r"^src/(?P<mod>\w+)\.rs:(?P<line>\d+):\d+: error(?P<rest>.*)$")


def have_cargo() -> bool:
    return shutil.which("cargo") is not None and shutil.which("rustc") is not None


def _run_check(
    modules: dict[str, str], workdir: Path, env: dict[str, str], with_rt: bool
) -> dict[str, list[str]]:
    (workdir / "src").mkdir(parents=True, exist_ok=True)
    dep = rt_dep() if with_rt else ""
    (workdir / "Cargo.toml").write_text(CARGO_TOML.format(rt_dep=dep))
    for stale in (workdir / "src").glob("*.rs"):
        stale.unlink()
    names = sorted(modules)
    (workdir / "src" / "lib.rs").write_text("".join(f"pub mod {n};\n" for n in names))
    for name, text in modules.items():
        (workdir / "src" / f"{name}.rs").write_text(text)
    base = ["cargo", "check", "--message-format=short", "--color=never"]
    done = None
    for extra in (["--offline"], []):
        done = subprocess.run(
            base + extra, cwd=workdir, env=env, capture_output=True, text=True, check=False
        )
        if done.returncode == 0 or "src/" in done.stderr:
            break
    assert done is not None
    errors: dict[str, list[str]] = {n: [] for n in names}
    for line in done.stderr.splitlines():
        m = ERROR.match(line)
        if m:
            errors[m["mod"]].append(f"{m['line']}:{m['rest'].strip()}")
    if done.returncode != 0 and not any(errors.values()):
        raise RuntimeError(f"cargo check failed without a located error:\n{done.stderr[-2000:]}")
    return errors


def check_modules(
    modules: dict[str, str],
    workdir: Path,
    target_dir: Path | None = None,
    with_runtime_crate: bool = True,
) -> dict[str, list[str]]:
    """`cargo check` every module; returns module -> compiler error lines (empty = clean).

    rustc reports borrow-check errors only when type-check succeeded crate-wide, so failing
    modules are removed and the rest re-checked until the set is stable.
    """
    env = dict(os.environ)
    if target_dir is not None:
        env["CARGO_TARGET_DIR"] = str(target_dir)
    remaining, failed = dict(modules), {}
    for _ in range(8):
        if not remaining:
            break
        errors = _run_check(remaining, workdir, env, with_runtime_crate)
        bad = {n: e for n, e in errors.items() if e}
        if not bad:
            break
        failed.update(bad)
        remaining = {n: t for n, t in remaining.items() if n not in bad}
    return {**{n: [] for n in modules}, **failed}


def run_binary(
    modules: dict[str, str], main_rs: str, workdir: Path, target_dir: Path, release: bool = False
) -> list[str]:
    """Build a binary crate (modules + main.rs) and return the lines it prints."""
    (workdir / "src").mkdir(parents=True, exist_ok=True)
    dep = rt_dep()
    (workdir / "Cargo.toml").write_text(CARGO_TOML.format(rt_dep=dep))
    for name, text in modules.items():
        (workdir / "src" / f"{name}.rs").write_text(text)
    (workdir / "src" / "main.rs").write_text(main_rs)
    env = {**os.environ, "CARGO_TARGET_DIR": str(target_dir)}
    done = subprocess.run(
        ["cargo", "run", "--quiet", "--color=never", *(["--release"] if release else [])],
        cwd=workdir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        raise RuntimeError(f"cargo run failed:\n{done.stderr[-3000:]}")
    return done.stdout.splitlines()


def run_cargo_tests(
    modules: dict[str, str], workdir: Path, target_dir: Path, release: bool = False
) -> tuple[bool, str]:
    """`cargo test` a crate made of `modules`; returns (all passed, combined output)."""
    (workdir / "src").mkdir(parents=True, exist_ok=True)
    dep = rt_dep()
    (workdir / "Cargo.toml").write_text(CARGO_TOML.format(rt_dep=dep))
    for stale in (workdir / "src").glob("*.rs"):
        stale.unlink()
    (workdir / "src" / "lib.rs").write_text("".join(f"pub mod {n};\n" for n in sorted(modules)))
    for name, text in modules.items():
        (workdir / "src" / f"{name}.rs").write_text(text)
    env = {**os.environ, "CARGO_TARGET_DIR": str(target_dir)}
    cmd = ["cargo", "test", "--color=never", "--lib", *(["--release"] if release else [])]
    done = subprocess.run(cmd, cwd=workdir, env=env, capture_output=True, text=True, check=False)
    return done.returncode == 0, done.stdout + done.stderr


def check_layout(
    layout: dict[str, str], workdir: Path, target_dir: Path, test: bool = False
) -> tuple[bool, str]:
    """Write a project layout under `src/` of a scratch crate and `cargo check` (or `test`) it."""
    import shutil as _shutil

    _shutil.rmtree(workdir / "src", ignore_errors=True)
    for rel, text in layout.items():
        target = workdir / "src" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    dep = rt_dep()
    (workdir / "Cargo.toml").write_text(CARGO_TOML.format(rt_dep=dep))
    env = {**os.environ, "CARGO_TARGET_DIR": str(target_dir)}
    cmd = ["cargo", "test" if test else "check", "--color=never", "--lib"]
    done = subprocess.run(cmd, cwd=workdir, env=env, capture_output=True, text=True, check=False)
    return done.returncode == 0, done.stdout + done.stderr


def check_with_dependencies(
    modules: dict[str, str], dependencies: str, workdir: Path, target_dir: Path
) -> tuple[bool, str]:
    """`cargo check` with exactly the `[dependencies]` block a result asked for."""
    (workdir / "src").mkdir(parents=True, exist_ok=True)
    head = '[package]\nname = "scratch"\nversion = "0.0.0"\nedition = "2024"\n\n'
    (workdir / "Cargo.toml").write_text(head + dependencies)
    for stale in (workdir / "src").glob("*.rs"):
        stale.unlink()
    (workdir / "src" / "lib.rs").write_text("".join(f"pub mod {n};\n" for n in sorted(modules)))
    for name, text in modules.items():
        (workdir / "src" / f"{name}.rs").write_text(text)
    env = {**os.environ, "CARGO_TARGET_DIR": str(target_dir)}
    done = subprocess.run(
        ["cargo", "check", "--color=never", "--lib"],
        cwd=workdir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode == 0, done.stderr
