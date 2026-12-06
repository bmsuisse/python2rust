"""Project mode: translate a directory of Python modules into one Rust crate layout.

`translate_project(root, files, config)` parses every module, builds the import graph (cycles get a
diagnostic, PY2RS054), translates modules in dependency order so each one sees the symbols of the
modules it imports (functions, models, enums, constants, exceptions, aliases; relative imports,
`import a.b as m`, re-exports through `__init__.py`), and lays the result out as a crate:

    lib.rs                 `pub mod a; pub mod top;`
    a/mod.rs               the translated `a/__init__.py` (if any) + `pub mod b;` declarations
    a/b.rs                 the translated `a/b.py`
    top.rs                 the translated `top.py`

`ProjectResult.layout` maps those relative paths (under the crate's `src/`) to file contents.
Imports of project modules become `use crate::a::b::name;` (`pub use` inside `__init__`);
imports of unknown project names or modules stay explicit TODOs (PY2RS055) naming the missing
module. Modules outside the project follow `import_map` / `library_map` as in single-file mode.
"""

from __future__ import annotations

import ast
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ..config import Config
from ..diagnostics import Diagnostic
from ..emit.crates import CrateSpec, required_crates
from ..emit.translate import TranslateResult, translate_source
from ..passes.raises import collect_catchable
from .names import mangle
from .symbols import ProjectContext, ProjectIndex

SKIP_DIRS = {"__pycache__", "venv", "node_modules", "site-packages", "build", "dist"}


@dataclass(frozen=True)
class ModuleInfo:
    name: str  # dotted Python module name
    path: str  # relative Python path (posix)
    rust_module: str  # crate-relative module path, e.g. `crate::a::b`
    rust_path: str  # relative file under src/, e.g. `a/b.rs` or `a/mod.rs`
    is_package: bool
    depends_on: tuple[str, ...]  # project modules this one imports
    external_imports: tuple[str, ...]  # root names of imports outside the project
    in_cycle: bool = False


@dataclass(frozen=True)
class ProjectResult:
    """Per-file results, the crate layout and project-level facts (all keyed deterministically)."""

    files: dict[str, TranslateResult]  # relative Python path -> result
    modules: tuple[ModuleInfo, ...]  # dependency order (dependencies first)
    layout: dict[str, str]  # relative path under src/ -> Rust source
    diagnostics: tuple[Diagnostic, ...]  # project-level: cycles
    stats: dict[str, int]  # summed per-file stats + modules / edges / cycles / unresolved.*
    dependencies: tuple[str, ...] = field(default=())  # names of the crates the code uses
    required_features: tuple[str, ...] = ()  # python2rust-rt features needed by any module
    required_crates: dict[str, CrateSpec] = field(default_factory=dict)  # merged crate specs


def _module_name(rel: Path) -> tuple[str, bool]:
    parts = list(rel.with_suffix("").parts)
    package = parts[-1] == "__init__"
    if package:
        parts.pop()
    return ".".join(parts), package


def _package_prefix(base: Path, paths: Sequence[Path]) -> tuple[str, ...]:
    """Detect when `base` is (or sits inside) a Python package imported by its own package name.

    For example, when translating `backend/` (which contains `backend/__init__.py`) and files inside
    it write `from backend.jobs import core`, preserving the `backend` prefix resolves all internal
    project imports instead of leaving them as PY2RS055 TODOs. Returns `()` when no file imports the
    enclosing package root, keeping flat-directory behaviour unchanged.
    """
    parts: list[str] = []
    cur = base
    while (cur / "__init__.py").is_file() and cur.name.isidentifier():
        parts.append(cur.name)
        if cur.parent == cur:
            break
        cur = cur.parent
    if not parts:
        return ()
    parts.reverse()
    top = parts[0]
    for p in paths:
        try:
            tree = ast.parse(p.read_text(encoding="utf-8", errors="replace"), filename=str(p))
        except OSError, SyntaxError, ValueError, RecursionError, MemoryError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                if any(a.name == top or a.name.startswith(f"{top}.") for a in node.names):
                    return tuple(parts)
            elif (
                isinstance(node, ast.ImportFrom)
                and node.level == 0
                and node.module
                and (node.module == top or node.module.startswith(f"{top}."))
            ):
                return tuple(parts)
    return ()


def _collect(root: Path, files: Sequence[str | Path] | None) -> list[Path]:
    if files is None:
        found = [
            p for p in sorted(root.rglob("*.py"))
            if not any(part in SKIP_DIRS or part.startswith(".") for part in p.relative_to(root).parts)
        ]  # fmt: skip
        return found
    out: list[Path] = []
    for f in files:
        text = str(f)
        if any(c in text for c in "*?["):
            out += sorted(p for p in root.glob(text) if p.is_file())
        else:
            out.append(root / text if not Path(text).is_absolute() else Path(text))
    return sorted(dict.fromkeys(out))


def _imports(
    tree: ast.Module, module: str, is_package: bool, index: ProjectIndex
) -> tuple[set[str], set[str]]:
    """(project modules imported, external root names) of one parsed module."""
    ctx = ProjectContext(index, module, is_package)
    inside: set[str] = set()
    outside: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                (inside if a.name in index.names else outside).add(
                    a.name if a.name in index.names else a.name.split(".")[0]
                )
        elif isinstance(node, ast.ImportFrom):
            target = ctx.absolute(node.module, node.level)
            if target is None or target not in index.names:
                if target:
                    outside.add(target.split(".")[0])
                continue
            inside.add(target)
            inside |= {
                f"{target}.{a.name}" for a in node.names if f"{target}.{a.name}" in index.names
            }
    inside.discard(module)
    return inside, outside - {n.split(".")[0] for n in inside}


def _order(names: list[str], edges: dict[str, set[str]]) -> tuple[list[str], list[list[str]]]:
    """Dependency order (dependencies first) and the import cycles (strongly connected components)."""
    index_of: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    order: list[str] = []
    cycles: list[list[str]] = []
    counter = 0
    for start in names:
        if start in index_of:
            continue
        work = [(start, iter(sorted(edges[start])))]
        index_of[start] = low[start] = counter
        counter += 1
        stack.append(start)
        on_stack.add(start)
        while work:
            node, it = work[-1]
            advanced = False
            for nxt in it:
                if nxt not in index_of:
                    index_of[nxt] = low[nxt] = counter
                    counter += 1
                    stack.append(nxt)
                    on_stack.add(nxt)
                    work.append((nxt, iter(sorted(edges[nxt]))))
                    advanced = True
                    break
                if nxt in on_stack:
                    low[node] = min(low[node], index_of[nxt])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index_of[node]:
                comp = []
                while True:
                    top = stack.pop()
                    on_stack.discard(top)
                    comp.append(top)
                    if top == node:
                        break
                comp.sort()
                order += comp  # components complete dependencies-first
                if len(comp) > 1:
                    cycles.append(comp)
    return order, cycles


def _rust_path(name: str, is_package: bool) -> str:
    parts = [mangle(p).removeprefix("r#") for p in name.split(".")]
    return "/".join([*parts, "mod.rs"]) if is_package else "/".join(parts) + ".rs"


def _layout(
    infos: list[ModuleInfo], files: dict[str, TranslateResult], names: set[str], packages: set[str]
) -> dict[str, str]:
    layout: dict[str, str] = {}
    children: dict[str, list[str]] = {"": []}
    for name in sorted(names):
        parent = name.rpartition(".")[0]
        children.setdefault(parent, []).append(name)
    for info in infos:
        layout[info.rust_path] = files[info.path].rust
    for parent, kids in children.items():
        decls = "".join(f"pub mod {mangle(k.rpartition('.')[2])};\n" for k in kids)
        if parent == "":
            layout["lib.rs"] = "// Generated by python2rust: the crate root.\n" + decls
        else:
            path = _rust_path(parent, True)
            body = layout.get(path, f"// Generated by python2rust: package {parent}.\n")
            layout[path] = body.rstrip("\n") + "\n\n" + decls
    return layout


def translate_project(
    root: str | Path,
    files: Sequence[str | Path] | None = None,
    config: Config | None = None,
) -> ProjectResult:
    """Translate the Python modules under `root` (all `*.py` by default, or `files`/globs)."""
    cfg = config or Config()
    base = Path(root).resolve()
    paths = _collect(base, files)
    pkg_prefix = _package_prefix(base, paths)
    modules: dict[str, tuple[Path, str, bool]] = {}  # name -> (path, relative posix, is_package)
    for p in paths:
        rel = p.resolve().relative_to(base)
        sub_name, package = _module_name(rel)
        name = ".".join((*pkg_prefix, sub_name)) if sub_name else ".".join(pkg_prefix)
        if name:
            modules[name] = (p, rel.as_posix(), package)
    names = set(modules)
    packages = {n for n, (_, _, pkg) in modules.items() if pkg}
    for n in list(names):  # parent packages without an __init__.py still exist as Rust modules
        parent = n.rpartition(".")[0]
        while parent:
            names.add(parent)
            parent = parent.rpartition(".")[0]
    index = ProjectIndex(names=names, packages=packages)
    sources: dict[str, str] = {}
    edges: dict[str, set[str]] = {n: set() for n in modules}
    external: dict[str, set[str]] = {}
    for name, (path, _rel, package) in modules.items():
        text = path.read_text(encoding="utf-8", errors="replace")
        sources[name] = text
        try:
            tree = ast.parse(text, filename=str(path))
        except SyntaxError, ValueError, RecursionError, MemoryError:
            external[name] = set()
            continue
        inside, outside = _imports(tree, name, package, index)
        edges[name] = {m for m in inside if m in modules}
        external[name] = outside
    order, cycles = _order(sorted(modules), edges)
    diagnostics = [
        Diagnostic(
            "PY2RS054", "warning", f"import cycle: {' -> '.join([*comp, comp[0]])}",
            modules[comp[0]][1], 1, 0, "cycle", "move shared definitions into a third module",
        )
        for comp in cycles
    ]  # fmt: skip
    cyclic = {m for comp in cycles for m in comp}
    for tree_name in modules:
        index.catchable |= collect_catchable(ast.parse(sources[tree_name]))
    results: dict[str, TranslateResult] = {}
    for name in order:
        path, rel, package = modules[name]
        results[name] = translate_source(
            sources[name], rel, cfg, project=ProjectContext(index, name, package)
        )
    infos = [
        ModuleInfo(
            name, modules[name][1], index.rust_path(name), _rust_path(name, modules[name][2]),
            modules[name][2], tuple(sorted(edges[name])), tuple(sorted(external[name])), name in cyclic,
        )
        for name in order
    ]  # fmt: skip
    by_path = {modules[n][1]: results[n] for n in order}
    layout = _layout(infos, by_path, names, packages)
    stats: dict[str, int] = {}
    for r in results.values():
        for k, v in r.stats.items():
            stats[k] = stats.get(k, 0) + v
    stats.update(
        modules=len(modules), edges=sum(len(e) for e in edges.values()), cycles=len(cycles)
    )
    stats["modules_clean"] = sum(1 for r in results.values() if r.stats["todo_count"] == 0)
    crates: dict[str, CrateSpec] = {}
    for r in results.values():
        for crate, spec in r.required_crates.items():
            merged = crates.setdefault(crate, {"version": spec["version"], "features": []})
            merged["features"] = sorted({*merged["features"], *spec["features"]})
    features = tuple(sorted({f for r in results.values() for f in r.required_features}))
    if "python2rust-rt" in crates:
        crates["python2rust-rt"]["features"] = list(features)
    glue_crates = required_crates("".join(layout.values()), set(features))  # lib.rs/mod.rs add none
    crates = {**glue_crates, **crates}
    return ProjectResult(
        by_path, tuple(infos), layout, tuple(diagnostics), stats, tuple(sorted(crates)), features,
        dict(sorted(crates.items())),
    )  # fmt: skip
