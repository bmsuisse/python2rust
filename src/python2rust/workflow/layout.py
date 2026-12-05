"""Where a project's top-level packages live, so module names start at the package.

`src/shop/cart.py` is the module `shop.cart` however the scope was chosen (`.` or `src`). The source
roots come from `pyproject.toml` (setuptools, hatch, uv's build backend, poetry), else from the
src layout itself: `src/` holding a package. Anything outside a source root is named from the scope
directory, as in a flat layout.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path, PurePosixPath
from typing import Any


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    if isinstance(value, dict):  # hatch `sources` may be {"src": ""}
        return [k for k in value if isinstance(k, str)]
    return []


def _get(doc: Any, *keys: str) -> Any:
    for k in keys:
        doc = doc.get(k) if isinstance(doc, dict) else None
    return doc


def _parent(path: str) -> str:
    return str(PurePosixPath(path).parent)


def declared_roots(doc: dict[str, Any]) -> list[str]:
    """Directories (relative to the project) that pyproject.toml says hold the top-level packages."""
    out: list[str] = []
    package_dir = _get(doc, "tool", "setuptools", "package-dir")
    if isinstance(package_dir, dict):
        for pkg, where in package_dir.items():
            if not isinstance(where, str):
                continue
            if pkg == "":
                out.append(where)
            elif PurePosixPath(where).name == str(pkg).rpartition(".")[2]:
                out.append(_parent(where))  # {"shop": "lib/shop"}: lib holds shop
    out += _strings(_get(doc, "tool", "setuptools", "packages", "find", "where"))
    for build in (
        _get(doc, "tool", "hatch", "build"),
        _get(doc, "tool", "hatch", "build", "targets", "wheel"),
    ):
        out += [_parent(p) for p in _strings(_get(build, "packages"))]
        out += _strings(_get(build, "sources"))
    for pkg in _get(doc, "tool", "poetry", "packages") or []:
        if isinstance(pkg, dict) and isinstance(pkg.get("from"), str):
            out.append(pkg["from"])
    uv = _get(doc, "tool", "uv", "build-backend")
    if isinstance(uv, dict) or _get(doc, "build-system", "build-backend") == "uv_build":
        out.append(str(uv.get("module-root", "src")) if isinstance(uv, dict) else "src")
    return out


def _package_names(doc: dict[str, Any]) -> list[str]:
    names = _strings(_get(doc, "tool", "uv", "build-backend", "module-name"))
    project = _get(doc, "project", "name")
    return names + ([_norm(project)] if isinstance(project, str) else [])


def source_roots(root: Path) -> tuple[list[Path], list[str]]:
    """(source root directories below `root`, deepest first; warnings). Never includes `root`."""
    root = root.resolve()
    warnings: list[str] = []
    doc: dict[str, Any] = {}
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            doc = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            warnings.append(f"pyproject.toml is unreadable ({exc}); using the directory layout")
    found: list[Path] = []
    for rel in declared_roots(doc):
        d = (root / rel).resolve()
        if d.is_dir() and d != root and d.is_relative_to(root) and d not in found:
            found.append(d)
    src = root / "src"
    if not found and src.is_dir():
        names = _package_names(doc)
        if any((p / "__init__.py").is_file() for p in src.iterdir() if p.is_dir()) or any(
            (src / n).is_dir() for n in names
        ):
            found.append(src.resolve())
    return sorted(found, key=lambda p: len(p.parts), reverse=True), warnings


def base_for(file: Path, roots: list[Path], fallback: Path) -> Path:
    """The directory `file`'s module name is counted from: its source root, else `fallback`."""
    return next((r for r in roots if file.is_relative_to(r)), fallback)
