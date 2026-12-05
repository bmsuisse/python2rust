"""Turning command-line paths (files, directories, `-`) into an ordered list of sources."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from python2rust.errors import UsageError

_SKIP_DIRS = {
    "__pycache__",
    "node_modules",
    "site-packages",
    "venv",
    "env",
    "build",
    "dist",
    "target",
}


@dataclass(frozen=True)
class Source:
    display: str  # stable name used in every output (posix, as given by the caller)
    rel: str  # path below the output directory (posix)
    text: str | None  # None when the file could not be read
    read_error: str | None = None
    root: str | None = None  # the directory argument it was found under (None: a file or stdin)


def _skip(part: str) -> bool:
    return part.startswith(".") or part in _SKIP_DIRS or part.endswith(".egg-info")


def _walk(root: Path, suffixes: tuple[str, ...]) -> list[Path]:
    """Files below `root`, never following a symlink out of it (a link could point anywhere)."""
    real = root.resolve()
    return sorted(
        p
        for p in root.rglob("*")
        if p.suffix in suffixes
        and not p.is_symlink()
        and p.is_file()
        and p.resolve().is_relative_to(real)
        and not any(_skip(part) for part in p.relative_to(root).parts[:-1])
    )


def _read(path: Path) -> tuple[str | None, str | None]:
    try:
        return path.read_text(encoding="utf-8"), None
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"cannot read {path}: {exc}"


def collect(
    paths: list[str], *, suffixes: tuple[str, ...] = (".py",), stdin_filename: str = "<stdin>.py"
) -> list[Source]:
    """Resolve `paths` to sources, sorted by display name, duplicates removed.

    Directories are walked recursively for `suffixes` files (hidden directories, virtualenvs and
    build output are skipped). Explicit files are accepted whatever their extension.
    """
    if not paths:
        raise UsageError("no input paths given (use a file, a directory, or - for stdin)")
    if paths.count("-") > 1:
        raise UsageError("stdin (-) can only be given once")
    found: dict[str, Source] = {}
    seen: set[Path] = set()

    def add(src: Source) -> None:
        if src.display in found:
            raise UsageError(f"two inputs resolve to the same name: {src.display}")
        found[src.display] = src

    for raw in paths:
        if raw == "-":
            add(Source(stdin_filename, Path(stdin_filename).name, sys.stdin.read()))
            continue
        path = Path(raw)
        if not path.exists():
            raise UsageError(f"path does not exist: {raw}")
        if path.is_dir():
            files = [(f, f.relative_to(path)) for f in _walk(path, suffixes)]
            if not files:
                raise UsageError(f"no {'/'.join(suffixes)} files found under: {raw}")
        else:
            files = [(path, Path(path.name))]
        for file, rel in files:
            key = file.resolve()
            if key in seen:
                continue
            seen.add(key)
            text, err = _read(file)
            add(Source(file.as_posix(), rel.as_posix(), text, err, raw if path.is_dir() else None))
    return [found[k] for k in sorted(found)]


def check_rel_collisions(sources: list[Source]) -> None:
    """With `-o DIR` two inputs must not map to the same output file."""
    seen: dict[str, str] = {}
    for s in sources:
        if (other := seen.setdefault(s.rel, s.display)) != s.display:
            raise UsageError(f"{other} and {s.display} would both be written to {s.rel}")
