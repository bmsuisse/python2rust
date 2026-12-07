"""`check`: compile the generated Rust in a scratch crate and report errors by category.

The scratch crate is a throwaway workspace of its own, so it never touches the user's project.
Each translated file becomes one module (`m000`, `m001`, ...). rustc keeps going past a broken
module, so a single `cargo check` covers a whole corpus. The same scratch crate runs `cargo clippy`
and `cargo test` for `verify`.

Rust lines map to Python lines through the core's `source_map` (exact). Only when a module has no
source map does a regex/window heuristic run, and its results are labelled `mapped_by: "approximate"`.
"""

from __future__ import annotations

import ast
import bisect
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from python2rust.errors import UsageError
from python2rust.verify import sandbox as sandbox_mod

# rustc error code -> stable category name. Anything else is "other"; parse errors are "syntax".
CATEGORIES: dict[str, str] = {
    "E0308": "type-mismatch",
    "E0277": "trait-bound",
    "E0599": "no-such-method",
    "E0425": "unresolved-name",
    "E0412": "unresolved-type",
    "E0432": "unresolved-import",
    "E0433": "unresolved-import",
    "E0382": "use-after-move",
    "E0499": "borrow",
    "E0502": "borrow",
    "E0505": "borrow",
    "E0506": "borrow",
    "E0507": "borrow",
    "E0596": "mutability",
    "E0384": "mutability",
    "E0282": "type-annotations-needed",
    "E0283": "type-annotations-needed",
    "E0106": "lifetime",
    "E0373": "lifetime",
    "E0061": "wrong-arg-count",
    "E0060": "wrong-arg-count",
    "E0423": "unresolved-name",
    "E0560": "no-such-field",
    "E0609": "no-such-field",
    "E0614": "type-mismatch",
    "E0369": "trait-bound",
    "E0728": "async",
    "E0752": "async",
}

_ITEM = re.compile(
    r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:(?:async|unsafe|const)\s+)*"
    r"(?:fn|struct|enum|trait|static|type|const)\s+(\w+)"
    r"|^\s*impl(?:<[^>]*>)?\s+(?:[\w:<>]+\s+for\s+)?(\w+)"
)
_TODO_WINDOW = (-1, 3)  # rust lines around a todo!() that still count as "inside" it


@dataclass
class CheckModule:
    """One Rust file to compile, with what is needed to map errors back to Python."""

    name: str  # the file's display name (Python path, or the .rs path)
    rust: str
    todos: list[dict[str, Any]] = field(default_factory=list)
    python: str | None = None
    # core source map: [{"rust_line", "py_file", "py_line", "py_end_line", "item"}]
    source_map: list[dict[str, Any]] | None = None
    # crates (version + features) the translation reported it needs, python2rust-rt included
    required_crates: dict[str, Any] | None = None
    # path below the crate's src/ in project mode ("shop/pricing.rs", "shop/mod.rs"); None: flat
    rust_path: str | None = None
    # translated tests of this file: [{"py_id", "rust_name", "status", ...}] (TranslateResult.tests)
    tests: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.source_map is not None:
            self.source_map = sorted(self.source_map, key=lambda e: e["rust_line"])


def categorize(code: str | None) -> str:
    return "syntax" if code is None else CATEGORIES.get(code, "other")


def _toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str | int | float):
        return json.dumps(v)
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{_toml_key(k)} = {_toml_value(x)}" for k, x in v.items()) + " }"
    raise UsageError(f"cannot write a value of type {type(v).__name__} to Cargo.toml")


def _toml_key(k: str) -> str:
    return k if re.fullmatch(r"[A-Za-z0-9_-]+", k) else json.dumps(k)


# Crates a dependency table may name without --allow-unvetted-deps, besides the ones the translation
# itself reports (CheckModule.required_crates) and the ones listed under `[deps] allow` of
# python2rust.toml. Registry crates run build scripts and proc-macros when compiled, so the
# default is a short list of widely used, audited crates rather than "anything on crates.io".
VETTED_CRATES = frozenset(
    {
        "serde", "serde_json", "indexmap", "chrono", "chrono-tz", "uuid", "utoipa", "utoipa-axum",
        "tokio", "tracing", "regex", "sha2", "sha1", "md-5", "base64", "thiserror", "anyhow",
        "once_cell", "itertools", "smallvec", "rand", "async-trait", "futures", "axum", "hyper",
        "http", "tower", "reqwest", "sqlx", "url", "toml", "serde_yml", "serde_yaml", "csv",
        "tempfile", "flate2", "redis", "jsonwebtoken", "clap", "polars", "ndarray", "rust_decimal",
        "quick-xml", "rusqlite", "duckdb", "postgres", "sea-orm", "deadpool-postgres",
        "unicode-normalization", "dotenvy", "rig-core", "fast-rich",
        "docling", "backon", "moka", "envy", "figment", "python2rust-rt",
    }
)  # fmt: skip
ALLOW_UNVETTED_DEFAULT: bool = (
    False  # the CLI sets it from --allow-unvetted-deps (module-wide opt-in)
)
_OPT_IN = "pass --allow-unvetted-deps to accept it, or list the crate under [deps] allow in python2rust.toml"


def configured_deps_allow(base: str | Path) -> set[str]:
    """`[deps] allow = [...]` of `<base>/python2rust.toml` (the project config; none: empty)."""
    path = Path(base) / "python2rust.toml"
    if not path.is_file():
        return set()
    try:
        allow = tomllib.loads(path.read_text(encoding="utf-8")).get("deps", {}).get("allow", [])
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise UsageError(f"cannot read {path}: {exc}") from exc
    if not isinstance(allow, list) or not all(isinstance(a, str) for a in allow):
        raise UsageError(f"[deps] allow in {path} must be a list of crate names")
    return set(allow)


@dataclass
class _Vet:
    allowed: set[str]
    root: Path | None
    allow_build_scripts: bool


def _vet_manifest_tables(data: dict[str, Any], where: str, relaxed: bool) -> None:
    """Tables that make cargo run or fetch code the dependency list does not show."""
    for key in ("patch", "replace"):
        if data.get(key):
            raise UsageError(f"{where}: [{key}] redirects crates to other sources; {_OPT_IN}")
    if relaxed:
        return
    if build := data.get("build-dependencies") or data.get("build_dependencies"):
        raise UsageError(
            f"{where}: [build-dependencies] ({', '.join(build)}) run on this machine; {_OPT_IN}"
        )
    for cfg, table in (data.get("target") or {}).items():
        for kind in ("dependencies", "build-dependencies"):
            if isinstance(table, dict) and table.get(kind):
                raise UsageError(
                    f"{where}: [target.{cfg}.{kind}] ({', '.join(table[kind])}) is not vetted; {_OPT_IN}"
                )


def _vet_table(table: dict[str, Any], where: str, vet: _Vet, base: Path, depth: int) -> None:
    for name, spec in table.items():
        if isinstance(spec, dict):
            if "git" in spec:
                raise UsageError(f"dependency {name!r} ({where}) is a git dependency; {_OPT_IN}")
            if "registry" in spec or "registry-index" in spec:
                raise UsageError(
                    f"dependency {name!r} ({where}) comes from an alternate registry; {_OPT_IN}"
                )
            if "path" in spec:
                _vet_path_dependency(base / str(spec["path"]), vet, depth + 1)
                continue
        package = str(spec.get("package", name)) if isinstance(spec, dict) else name
        if package not in vet.allowed:
            raise UsageError(
                f"dependency {package!r} ({where}) is not on the allow-list of vetted crates; {_OPT_IN}"
            )
        version = spec.get("version") if isinstance(spec, dict) else spec
        if not isinstance(version, str) or version.strip() in ("", "*"):
            # a registry crate without a version requirement resolves to whatever is newest
            raise UsageError(
                f"dependency {package!r} ({where}) has no pinned version requirement "
                f'(`version = "1"` or tighter); {_OPT_IN}'
            )


def _vet_path_dependency(crate: Path, vet: _Vet, depth: int = 0) -> None:
    """A path dependency: below the confinement root (MCP), no build script and not a proc-macro
    unless allowed, no hidden dependency tables, and its own dependencies vetted the same way.
    Cargo executes build scripts and proc-macros on the host, so an unvetted one is code execution."""
    crate = crate.resolve()
    if vet.root is not None and not crate.is_relative_to(vet.root):
        raise UsageError(f"path dependency {crate} is outside the allowed root {vet.root}")
    try:
        data = tomllib.loads((crate / "Cargo.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise UsageError(f"cannot read the manifest of path dependency {crate}: {exc}") from exc
    lib = data.get("lib", {})
    proc_macro = lib.get("proc-macro") is True or lib.get("proc_macro") is True
    builds = (crate / "build.rs").exists() or data.get("package", {}).get("build") not in (
        None,
        False,
    )
    # a proc-macro runs on the host at compile time: only a registry crate on the allow-list is
    # accepted, never one that merely lives at a path, whatever its name (`async-trait` at a path
    # is not async-trait)
    if (builds or proc_macro) and not vet.allow_build_scripts:
        raise UsageError(
            f"path dependency {crate.name} has a build script or is a proc-macro: cargo would run "
            f"code on this machine. Only registry proc-macros of vetted crates are accepted, never a "
            f"path crate, whatever its name; --allow-build-scripts permits this one, or "
            f"--allow-unvetted-deps"
        )
    _vet_manifest_tables(data, f"path dependency {crate.name}", vet.allow_build_scripts)
    if depth < 5:
        _vet_table(
            data.get("dependencies") or {}, f"path dependency {crate.name}", vet, crate, depth
        )


def read_dependencies(
    cargo_toml: str,
    *,
    root: str | Path | None = None,
    allow_build_scripts: bool = False,
    allow_unvetted_deps: bool | None = None,
    extra_allowed: Iterable[str] = (),
) -> dict[str, Any]:
    """Return the `[dependencies]` table of a Cargo.toml (or `[workspace.dependencies]` for a root).

    `workspace = true` entries are resolved against the workspace table, and relative `path`
    dependencies are made absolute so they still resolve from the scratch crate. The table comes
    from a file this tool did not write, so it is vetted unless `allow_unvetted_deps` (default: the
    CLI's `--allow-unvetted-deps`): registry crates must be on the allow-list (`VETTED_CRATES`, the
    crates the translation reports in `extra_allowed`, `[deps] allow` of python2rust.toml in `root`
    or the working directory); git dependencies, alternate registries, `[build-dependencies]`,
    `[target.*.dependencies]`, `[patch]`/`[replace]`, and path dependencies with a build script or
    that are proc-macros (unless `allow_build_scripts`) are refused, naming the crate. With `root`
    (confined mode, used by the MCP server) path dependencies must also live below `root`.
    """
    path = Path(cargo_toml)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise UsageError(f"--deps-from file does not exist: {cargo_toml}") from None
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise UsageError(f"cannot read {cargo_toml}: {exc}") from exc
    ws = data.get("workspace", {}).get("dependencies", {})
    deps = dict(data.get("dependencies") or ws)
    for name, spec in list(deps.items()):
        if isinstance(spec, dict) and spec.get("workspace"):
            base = ws.get(name)
            if base is None:
                raise UsageError(f"{name} uses workspace = true but {cargo_toml} has no such entry")
            base = {"version": base} if isinstance(base, str) else dict(base)
            extra = {k: v for k, v in spec.items() if k != "workspace"}
            feats = [*base.get("features", []), *extra.pop("features", [])]
            spec = {**base, **extra, **({"features": feats} if feats else {})}
        if isinstance(spec, dict) and "path" in spec and not os.path.isabs(str(spec["path"])):
            spec = {**spec, "path": str((path.parent / str(spec["path"])).resolve())}
        deps[name] = spec
    if allow_unvetted_deps is None:
        allow_unvetted_deps = ALLOW_UNVETTED_DEFAULT
    if root is not None:
        for spec in deps.values():  # confinement is not an "unvetted" matter: it always applies
            if isinstance(spec, dict) and "path" in spec:
                resolved = Path(str(spec["path"])).resolve()
                if not resolved.is_relative_to(Path(root).resolve()):
                    raise UsageError(
                        f"path dependency {resolved} is outside the allowed root {Path(root).resolve()}"
                    )
    if not allow_unvetted_deps:
        resolved_root = Path(root).resolve() if root is not None else None
        vet = _Vet(
            {*VETTED_CRATES, *extra_allowed, *configured_deps_allow(resolved_root or Path.cwd())},
            resolved_root,
            allow_build_scripts,
        )
        _vet_manifest_tables(data, str(cargo_toml), relaxed=False)
        _vet_table(deps, str(cargo_toml), vet, path.parent, 0)
    return deps


RUST_KEYWORDS = frozenset(
    [
        "as",
        "async",
        "await",
        "break",
        "const",
        "continue",
        "else",
        "enum",
        "extern",
        "false",
        "fn",
        "for",
        "if",
        "impl",
        "in",
        "let",
        "loop",
        "match",
        "mod",
        "move",
        "mut",
        "pub",
        "ref",
        "return",
        "static",
        "struct",
        "trait",
        "true",
        "type",
        "unsafe",
        "use",
        "where",
        "while",
        "dyn",
        "abstract",
        "become",
        "box",
        "do",
        "final",
        "macro",
        "override",
        "priv",
        "typeof",
        "unsized",
        "virtual",
        "yield",
        "try",
        "gen",
    ]
)


def rust_ident(name: str) -> str:
    """A module name as Rust code must spell it (`dyn` -> `r#dyn`; the file stays `dyn.rs`)."""
    return f"r#{name}" if name in RUST_KEYWORDS else name


LIB_ALLOW = "#![allow(unused, dead_code, unreachable_code, non_snake_case, non_camel_case_types)]"
TREE_MARKER = "// python2rust: generated module tree (do not edit)"


def module_tree(rel_paths: list[str]) -> tuple[str, dict[str, str]]:
    """`lib.rs` text and the `pub mod` footers of package `mod.rs` files for a project layout.

    `pkg/__init__.py` is `pkg/mod.rs`; a directory without a `mod.rs` becomes an inline module in
    `lib.rs` (or in its parent), so every path in `rel_paths` is reachable from the crate root.
    """
    rels = set(rel_paths)
    footers: dict[str, list[str]] = {}
    for rel in rels:
        p = Path(rel)
        mod_dir, name = (
            (p.parent.parent, p.parent.name) if p.name == "mod.rs" else (p.parent, p.stem)
        )
        if mod_dir == Path("."):
            continue
        host = (mod_dir / "mod.rs").as_posix()
        if host in rels:
            footers.setdefault(host, []).append(f"pub mod {rust_ident(name)};")
    tree: dict[str, Any] = {}
    for rel in sorted(rels):
        node = tree
        for d in Path(rel).parts[:-1]:
            node = node.setdefault(d, {})
        node[Path(rel).parts[-1]] = None

    def emit(node: dict[str, Any], depth: int) -> list[str]:
        pad = "    " * depth
        out: list[str] = []
        for name, child in sorted(node.items()):
            if child is None:
                if name not in ("mod.rs", "lib.rs"):
                    out.append(f"{pad}pub mod {rust_ident(Path(name).stem)};")
            elif "mod.rs" in child:
                out.append(f"{pad}pub mod {rust_ident(name)};")
            else:
                out += [f"{pad}pub mod {rust_ident(name)} {{", *emit(child, depth + 1), f"{pad}}}"]
        return out

    lib = "\n".join([TREE_MARKER, LIB_ALLOW, *emit(tree, 0)]) + "\n"
    return lib, {k: "\n" + "\n".join(sorted(v)) + "\n" for k, v in footers.items()}


def layout_mode(modules: list[CheckModule]) -> bool:
    """True when every module knows its place in the crate (project mode)."""
    return bool(modules) and all(m.rust_path for m in modules)


def rust_module_path(rust_path: str) -> str:
    """`shop/pricing.rs` -> `shop::pricing`, `shop/mod.rs` -> `shop`."""
    parts = rust_path.removesuffix(".rs").split("/")
    if parts[-1] == "mod":
        parts.pop()
    return "::".join(rust_ident(p) for p in parts)


def crate_module_name(modules: list[CheckModule], i: int) -> str:
    """How Rust code in the scratch crate names module `i`: `m000`, or its path in project mode."""
    rust_path = modules[i].rust_path
    return rust_module_path(rust_path) if layout_mode(modules) and rust_path else f"m{i:03d}"


def write_scratch_crate(root: Path, modules: list[CheckModule], deps: dict[str, Any]) -> list[str]:
    """Create the scratch crate under `root`; returns the module names in order."""
    (root / "src").mkdir(parents=True)
    dep_lines = [f"{_toml_key(k)} = {_toml_value(v)}" for k, v in sorted(deps.items())]
    manifest = [
        "[package]",
        'name = "python2rust_check"',
        'version = "0.0.0"',
        'edition = "2024"',
        "publish = false",
        "",
        "[workspace]",
        "",
        "[dependencies]",
        *dep_lines,
        "",
    ]
    (root / "Cargo.toml").write_text("\n".join(manifest), encoding="utf-8")
    if layout_mode(modules):  # project mode: the files sit where `use crate::a::b` expects them
        paths = [str(m.rust_path) for m in modules]
        lib, footers = module_tree(paths)
        (root / "src" / "lib.rs").write_text(lib, encoding="utf-8")
        for rel, m in zip(paths, modules, strict=True):
            dest = root / "src" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(m.rust.rstrip("\n") + "\n" + footers.get(rel, ""), encoding="utf-8")
        return [p.removesuffix(".rs") for p in paths]
    names = [f"m{i:03d}" for i in range(len(modules))]
    lib = [LIB_ALLOW]
    lib += [f"pub mod {n};" for n in names]
    (root / "src" / "lib.rs").write_text("\n".join(lib) + "\n", encoding="utf-8")
    for n, m in zip(names, modules, strict=True):
        (root / "src" / f"{n}.rs").write_text(m.rust, encoding="utf-8")
    return names


def _python_defs(source: str | None) -> dict[str, int]:
    if not source:
        return {}
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    defs: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            defs.setdefault(node.name, node.lineno)
    return defs


def map_line(source_map: list[dict[str, Any]], rust_line: int) -> dict[str, Any] | None:
    """The source-map entry covering `rust_line`: the one with the largest rust_line <= it."""
    keys = [e["rust_line"] for e in source_map]
    i = bisect.bisect_right(keys, rust_line) - 1
    return source_map[i] if i >= 0 else None


def locate(module: CheckModule, rust_line: int, defs: dict[str, int]) -> dict[str, Any]:
    """Map a Rust line to Python: exactly via the source map, else approximately (labelled)."""
    todo_id = next((t["id"] for t in module.todos if t["rust_line"] == rust_line), None)
    if module.source_map:
        if e := map_line(module.source_map, rust_line):
            return {
                "python_line": e["py_line"],
                "mapped_by": "source_map",
                "item": e.get("item"),
                "todo_id": todo_id,
            }
        return {"python_line": None, "mapped_by": None, "item": None, "todo_id": todo_id}
    lo, hi = _TODO_WINDOW
    for t in module.todos:
        if t["rust_line"] + lo <= rust_line <= t["rust_line"] + hi:
            return {
                "python_line": t["line"],
                "mapped_by": "approximate",
                "item": None,
                "todo_id": t["id"],
            }
    lines = module.rust.splitlines()
    for i in range(min(rust_line, len(lines)) - 1, -1, -1):
        m = _ITEM.match(lines[i])
        if m and (name := m.group(1) or m.group(2)) in defs:
            return {
                "python_line": defs[name],
                "mapped_by": "approximate",
                "item": name,
                "todo_id": todo_id,
            }
    return {"python_line": None, "mapped_by": None, "item": None, "todo_id": todo_id}


def _suggestions(d: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for node in (d, *d.get("children", [])):
        for sp in node.get("spans", []):
            if sp.get("suggested_replacement") is not None:
                out.append(
                    {
                        "byte_start": sp["byte_start"],
                        "byte_end": sp["byte_end"],
                        "replacement": sp["suggested_replacement"],
                        "applicability": sp.get("suggestion_applicability"),
                        "code": (d.get("code") or {}).get("code"),
                    }
                )
    return out


def diagnostics_from(
    messages: list[dict[str, Any]],
    modules: list[CheckModule],
    names: list[str],
    *,
    levels: tuple[str, ...] = ("error",),
    suggestions: bool = False,
) -> list[dict[str, Any]]:
    """Turn rustc/clippy `compiler-message`s into diagnostics with category and Python line.

    With `suggestions`, each diagnostic also lists the compiler's own suggested edits (byte spans in
    the module file plus applicability), the raw material of the deterministic autofixer.
    """
    by_file = {f"src/{n}.rs": (n, m) for n, m in zip(names, modules, strict=True)}
    defs = {n: _python_defs(m.python) for n, m in zip(names, modules, strict=True)}
    out: list[dict[str, Any]] = []
    for msg in messages:
        d = msg["message"]
        level = "error" if str(d.get("level", "")).startswith("error") else d.get("level")
        if level not in levels:
            continue
        if d["message"].startswith(("aborting due to", "could not compile")) or (
            level == "warning" and "generated" in d["message"] and "warning" in d["message"]
        ):
            continue
        code = (d.get("code") or {}).get("code")
        span = next((s for s in d.get("spans", []) if s.get("is_primary")), None)
        mod_name, module = by_file.get(span["file_name"] if span else "", (None, None))
        where: dict[str, Any] = {
            "python_line": None,
            "mapped_by": None,
            "item": None,
            "todo_id": None,
        }
        if module and span and mod_name:
            where = locate(module, span["line_start"], defs[mod_name])
        out.append(
            {
                "file": module.name if module else None,
                "rust_file": span["file_name"] if span else None,
                "rust_line": span["line_start"] if span else None,
                "rust_col": span["column_start"] if span else None,
                "level": level,
                "code": code,
                "category": categorize(code) if level == "error" else "lint",
                "message": d["message"],
                **where,
                **({"suggestions": _suggestions(d)} if suggestions else {}),
            }
        )
    out.sort(
        key=lambda e: (e["file"] or "", e["rust_line"] or 0, e["rust_col"] or 0, e["code"] or "")
    )
    return out


class ToolError(Exception):
    """A tool that exists on PATH could not be run (timeout, OS error); not the same as missing."""


def tool_version(tool: str) -> str | None:
    """The tool's `--version`; None only when the binary is not on PATH. Raises ToolError otherwise."""
    exe = shutil.which(tool)
    if exe is None:
        return None
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        raise ToolError(f"{tool} --version timed out after 20s") from None
    except (OSError, subprocess.SubprocessError) as exc:
        raise ToolError(f"{tool} could not be run: {exc}") from exc
    return out.stdout.strip() or None


def clippy_version() -> str | None:
    """`cargo clippy --version`; None when clippy is not installed. Raises ToolError on a failure to run."""
    cargo = shutil.which("cargo")
    if cargo is None:
        return None
    try:
        out = subprocess.run(
            [cargo, "clippy", "--version"], capture_output=True, text=True, timeout=30
        )
    except subprocess.TimeoutExpired:
        raise ToolError("cargo clippy --version timed out after 30s") from None
    except (OSError, subprocess.SubprocessError) as exc:
        raise ToolError(f"cargo clippy could not be run: {exc}") from exc
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None


TARGET_DIR_ENV = "PYTHON2RUST_TARGET_DIR"


def _cache_root() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "python2rust"


def _cache_dir(deps: dict[str, Any] | None = None, sandboxed: bool = False) -> Path:
    """The cargo target dir: PYTHON2RUST_TARGET_DIR, else one per dependency table.

    Keeping tables apart avoids rebuilding everything when the dependency set changes and avoids
    two different tables fighting over one build directory lock; the same table reuses its build.
    Sandboxed runs get their own (`-sandbox` suffix): the compile there is hostile code that can
    write the dir, so an unsandboxed cargo must never reuse what it left behind, and the sandbox's
    private cargo home gives registry sources another path, which cargo fingerprints.
    """
    suffix = "-sandbox" if sandboxed else ""
    if override := os.environ.get(TARGET_DIR_ENV):
        return Path(override + suffix)
    key = hashlib.sha256(json.dumps(deps or {}, sort_keys=True, default=str).encode()).hexdigest()[
        :12
    ]
    return _cache_root() / "check-target" / (key + suffix)


@dataclass
class CargoRun:
    """Raw outcome of one cargo invocation in the scratch crate."""

    status: str  # "ran" | "skipped" | "failed"
    reason: str | None = None
    version: str | None = None
    available: bool = False
    returncode: int | None = None
    messages: list[dict[str, Any]] = field(default_factory=list)  # compiler-message records
    executables: list[str] = field(default_factory=list)
    text: str = ""  # non-JSON stdout (test output)
    stderr: str = ""
    names: list[str] = field(default_factory=list)
    scratch_dir: str | None = None
    deps_source: str = "none"  # custom (--deps-from) | default | none (std only)
    notes: list[str] = field(default_factory=list)


NO_DEFAULT_DEPS_ENV = "PYTHON2RUST_NO_DEFAULT_DEPS"

# The crates generated code is expected to use. `--deps-from` replaces this table entirely.
DEFAULT_DEPS: dict[str, Any] = {
    "serde": {"version": "1", "features": ["derive"]},
    "serde_json": "1",
    "indexmap": {"version": "2", "features": ["serde"]},
    "chrono": {"version": "0.4", "features": ["serde"]},
    "uuid": {"version": "1", "features": ["serde", "v4"]},
    "utoipa": {"version": "5", "features": ["uuid", "chrono", "indexmap", "axum_extras"]},
}


# Same features as the repository's rt/Cargo.toml (rt_lib.rs gates its helpers on them); the check
# crate enables exactly the ones the translation reports in `required_features`.
_RT_MANIFEST = """[package]
name = "python2rust-rt"
version = "0.12.0"
edition = "2024"
publish = false

[dependencies]
serde_json = { version = "1", features = ["preserve_order"] }
regex = { version = "1", optional = true }
sha2 = { version = "0.10", optional = true }
md-5 = { version = "0.10", optional = true }
base64 = { version = "0.22", optional = true }
axum = { version = "0.8", optional = true }
serde = { version = "1", features = ["derive"] }

[features]
default = []
regex = ["dep:regex"]
hash = ["dep:sha2", "dep:md-5"]
base64 = ["dep:base64"]
pydantic = []
fastapi = []
axum = ["fastapi", "dep:axum"]
arc = []
all = ["regex", "hash", "base64", "pydantic", "fastapi"]
"""


def _bundled_runtime_crate() -> Path | None:
    """The `python2rust-rt` crate written from the `rt_lib.rs` that ships inside the package.

    A wheel has no repo checkout, so the crate is materialised once per content hash under the
    cache dir (single source of truth: `python2rust/core/rt_lib.rs`, also what `vendor_runtime`
    inlines). None when the file is missing or the cache dir is not writable.
    """
    try:
        lib = resources.files("python2rust.core").joinpath("rt_lib.rs").read_text(encoding="utf-8")
        crate = _cache_root() / f"rt-{hashlib.sha256(lib.encode()).hexdigest()[:12]}"
        for rel, text in (("Cargo.toml", _RT_MANIFEST), ("src/lib.rs", lib)):
            dest = crate / rel
            if not dest.is_file() or dest.read_text(encoding="utf-8") != text:
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_name(f".{dest.name}.{os.getpid()}")
                tmp.write_text(text, encoding="utf-8")
                tmp.replace(dest)  # atomic: concurrent runs never see half a file
        return crate
    except ModuleNotFoundError, OSError:
        return None


def runtime_crate_path() -> Path | None:
    """The `python2rust-rt` crate: `PYTHON2RUST_RT_PATH` if it holds one, else the bundled one."""
    override = os.environ.get("PYTHON2RUST_RT_PATH")
    if override and (Path(override) / "Cargo.toml").is_file():
        return Path(override)
    return _bundled_runtime_crate()


def default_dependencies() -> tuple[dict[str, Any], list[str]]:
    """The default dependency table, plus notes about what could not be included."""
    deps, notes = dict(DEFAULT_DEPS), []
    if (rt := runtime_crate_path()) is not None:
        deps["python2rust-rt"] = {"path": str(rt)}
    else:
        notes.append(
            "python2rust-rt could not be written to the cache dir (set XDG_CACHE_HOME or "
            "PYTHON2RUST_RT_PATH); code that uses it shows up as unresolved-import"
        )
    return deps, notes


def with_required_crates(deps: dict[str, Any], modules: list[CheckModule]) -> dict[str, Any]:
    """`deps` plus the crates and features the translations report they need (their union).

    python2rust-rt keeps its local path and gets exactly the reported features; any other crate the
    code uses (tokio, tracing, ...) is added when missing and its features are merged in.
    """
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in deps.items()}
    for module in modules:
        for name, spec in (module.required_crates or {}).items():
            have = out.get(name)
            local = name == "python2rust-rt" and runtime_crate_path()
            if local and not (isinstance(have, dict) and "path" in have):
                # the runtime ships with the tool; it is not on crates.io
                have = {
                    "path": str(local),
                    **(
                        {"features": have["features"]}
                        if isinstance(have, dict) and "features" in have
                        else {}
                    ),
                }
            if have is None:
                out[name] = {"version": spec["version"], "features": sorted(spec["features"])}
                continue
            base = {"version": have} if isinstance(have, str) else dict(have)
            base["features"] = sorted({*base.get("features", []), *spec["features"]})
            out[name] = base
    return out


TEST_LINE = re.compile(r"^test (\S+) \.\.\. (ok|FAILED|ignored)", re.M)
_TEST_RESULT = re.compile(r"^test result: ", re.M)


def has_test_output(run: CargoRun) -> bool:
    """The test harness ran and printed `test x ... ok` / `test result:` lines.

    `cargo test` exits 101 when a test fails (or panics) without any rustc error; that is a test
    failure, not a dependency or manifest failure. Only a run with no test output at all is one.
    """
    return bool(TEST_LINE.search(run.text) or _TEST_RESULT.search(run.text))


def _resolution_failed(run: CargoRun) -> bool:
    """cargo failed without a single rustc error: dependency resolution, manifest, network."""
    errors = any(str(m["message"].get("level", "")).startswith("error") for m in run.messages)
    return run.status == "ran" and bool(run.returncode) and not errors and not has_test_output(run)


def run_cargo(
    modules: list[CheckModule],
    sub: str = "check",
    *,
    deps_from: str | None = None,
    offline: bool = False,
    timeout: float = 300,
    target_dir: str | None = None,
    keep: bool = False,
    default_deps: bool = True,
    deps_root: str | Path | None = None,
    allow_build_scripts: bool = False,
    test_args: Sequence[str] = (),
    sandbox: bool = False,
    allow_unvetted_deps: bool | None = None,
) -> CargoRun:
    """Run `cargo <sub>` (check | clippy | test) over `modules`; never raises for a missing cargo.

    With `sandbox` (or inside `sandbox.confine()`, which the MCP server uses) the compile runs under
    the OS sandbox of `verify/sandbox.py`: no network, reads confined; a missing sandbox tool raises
    UsageError instead of compiling unconfined.

    `test` runs the library's unit tests only (`--lib`: a `///` block that rustdoc would compile as
    a doctest is documentation, not a test) and passes `test_args` to the test harness, e.g.
    `["--exact", "--skip", "m000::tests::t"]`.

    Dependencies: `--deps-from` if given, else the default table (serde, serde_json, indexmap,
    chrono, uuid, utoipa with its features, python2rust-rt when found). If the default table cannot
    be resolved (offline, no cache) the run is retried with std only, and a note says so.
    """
    attempts: list[tuple[str, dict[str, Any], list[str]]]
    if deps_from:
        attempts = [
            (
                "custom",
                read_dependencies(
                    deps_from,
                    root=deps_root,
                    allow_build_scripts=allow_build_scripts,
                    allow_unvetted_deps=allow_unvetted_deps,
                    extra_allowed={n for m in modules for n in (m.required_crates or {})},
                ),
                [],
            )
        ]
    elif default_deps and os.environ.get(NO_DEFAULT_DEPS_ENV) != "1":
        deps, notes = default_dependencies()
        attempts = [("default", with_required_crates(deps, modules), notes), ("none", {}, [])]
    else:
        attempts = [("none", with_required_crates({}, modules), [])]
    run = CargoRun("skipped")
    previous = ""
    for source, deps, notes in attempts:
        run = _cargo_once(
            modules, sub, deps, offline, timeout, target_dir, keep, test_args,
            sandbox=sandbox, deps_root=deps_root,
        )  # fmt: skip
        run.deps_source, run.notes = source, [*notes, *run.notes]
        if previous:
            run.notes.append(previous)
        if not _resolution_failed(run) or source != "default":
            break
        tail = " ".join(run.stderr.strip().splitlines()[-2:])
        previous = (
            f"the default dependency table could not be resolved ({tail}); retried with std only, "
            "so crate imports show up as unresolved-import. Use --deps-from or fix the network"
        )
    return run


def _exec(cmd: list[str], sub: str, timeout: float, run: CargoRun, cwd: str | None = None) -> None:
    """Run a cargo command, filling `run` with its compiler messages and test text."""
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd)
    except subprocess.TimeoutExpired:
        run.status, run.reason = "failed", f"cargo {sub} timed out after {timeout:g}s"
        return
    run.status, run.returncode, run.stderr = "ran", proc.returncode, proc.stderr
    text: list[str] = []
    for raw in proc.stdout.splitlines():
        try:
            msg = json.loads(raw)
        except ValueError:
            text.append(raw)
            continue
        if isinstance(msg, dict):
            if msg.get("reason") == "compiler-message":
                run.messages.append(msg)
            elif msg.get("reason") == "compiler-artifact" and isinstance(
                msg.get("executable"), str
            ):
                run.executables.append(msg["executable"])
    run.text = "\n".join(text)


def run_in_crate(
    crate_dir: str | Path,
    sub: str = "check",
    *,
    offline: bool = False,
    timeout: float = 300,
    target_dir: str | None = None,
    sandbox: bool = False,
) -> CargoRun:
    """Run `cargo <sub>` in an existing crate (used by `port`); never raises for a missing cargo.

    Sandboxed like `run_cargo` (`sandbox`, `sandbox.confine()` or the CLI policy): the crate is
    readable, only the target dir is writable, and dependencies are fetched first (no network)."""
    run = CargoRun("skipped")
    cargo = shutil.which("cargo")
    if cargo is None:
        run.reason = (
            "cargo was not found on PATH; install Rust (https://rustup.rs) to compile-check"
        )
        return run
    run.available = True
    sandbox = sandbox_mod.resolve(sandbox)
    try:
        run.version = tool_version("cargo")
    except ToolError as exc:
        run.status, run.reason = "failed", str(exc)
        return run
    crate = Path(crate_dir).resolve()
    manifest = crate / "Cargo.toml"
    tdir = Path(target_dir) if target_dir else crate / "target"
    cmd = [cargo, sub, "--message-format=json", "--color=never", "--manifest-path", str(manifest)]
    cmd += ["--target-dir", str(tdir)] if target_dir or sandbox else []
    cmd += ["--offline"] if offline or sandbox else []
    if not sandbox:
        _exec(cmd, sub, timeout, run)
        return run
    # the sandbox has no network and cannot write the lockfile: resolve and download first (cargo
    # fetch compiles and runs nothing)
    fetch = [cargo, "fetch", "--manifest-path", str(manifest), *(["--offline"] if offline else [])]
    try:
        got = subprocess.run(fetch, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        run.status, run.reason = "failed", f"cargo fetch timed out after {timeout:g}s"
        return run
    if got.returncode:
        run.status, run.returncode, run.stderr = "ran", got.returncode, got.stderr
        return run
    try:
        deps = tomllib.loads(manifest.read_text(encoding="utf-8")).get("dependencies") or {}
    except OSError, tomllib.TOMLDecodeError:
        deps = {}
    absolute = {
        n: {**d, "path": str((crate / str(d["path"])).resolve())} if "path" in d else d
        for n, d in deps.items()
        if isinstance(d, dict)
    }
    tdir.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="python2rust-box-"))
    try:
        reads = [crate, *_sandbox_reads(absolute, None)]
        cmd = sandbox_mod.wrap(cmd, tmp, allow_read=reads, allow_write=[tdir])
        _exec(cmd, sub, timeout, run, cwd=str(tmp))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return run


def _path_dependency_dirs(deps: dict[str, Any], depth: int = 0) -> list[Path]:
    """Directories of the path dependencies in `deps` and, recursively, of theirs (read access)."""
    out: list[Path] = []
    for spec in deps.values():
        if not isinstance(spec, dict) or "path" not in spec:
            continue
        crate = Path(str(spec["path"]))
        out.append(crate)
        try:
            sub = tomllib.loads((crate / "Cargo.toml").read_text(encoding="utf-8"))
        except OSError, tomllib.TOMLDecodeError:
            continue
        if depth < 5:
            nested = {
                k: {**v, "path": str((crate / str(v["path"])).resolve())}
                for k, v in (sub.get("dependencies") or {}).items()
                if isinstance(v, dict) and "path" in v
            }
            out += _path_dependency_dirs(nested, depth + 1)
    return out


def _sandbox_reads(deps: dict[str, Any], deps_root: str | Path | None) -> list[Path]:
    """What a sandboxed compile may read besides the scratch crate: the vetted path dependencies
    and the `Cargo.toml` of each directory above them up to `deps_root` (a workspace manifest the
    dependency inherits from), never `deps_root` itself, which holds the user's other files."""
    dirs = [d.resolve() for d in _path_dependency_dirs(deps)]
    reads = list(dirs)
    if deps_root is not None:
        top = Path(deps_root).resolve()
        for d in dirs:
            if d.is_relative_to(top):
                reads += [a / "Cargo.toml" for a in d.parents if a.is_relative_to(top)]
    return reads


def _cargo_once(
    modules: list[CheckModule],
    sub: str,
    deps: dict[str, Any],
    offline: bool,
    timeout: float,
    target_dir: str | None,
    keep: bool,
    test_args: Sequence[str] = (),
    *,
    sandbox: bool = False,
    deps_root: str | Path | None = None,
) -> CargoRun:
    run = CargoRun("skipped")
    cargo = shutil.which("cargo")
    if cargo is None:
        run.reason = (
            "cargo was not found on PATH; install Rust (https://rustup.rs) to compile-check"
        )
        return run
    run.available = True
    sandbox = sandbox_mod.resolve(sandbox)  # refuses here when a sandbox is required but missing
    try:
        run.version = tool_version("cargo")
        if sub == "clippy" and clippy_version() is None:
            run.reason = "clippy is not installed (rustup component add clippy)"
            return run
    except ToolError as exc:
        run.status, run.reason = "failed", str(exc)
        return run
    tmp = Path(tempfile.mkdtemp(prefix="python2rust-check-"))
    try:
        crate = tmp / "crate"
        run.names = write_scratch_crate(crate, modules, deps)
        tdir = Path(target_dir) if target_dir else _cache_dir(deps, sandbox)
        tdir.mkdir(parents=True, exist_ok=True)
        cmd = [cargo, sub, "--message-format=json", "--color=never", "--target-dir", str(tdir)]
        cmd += ["--manifest-path", str(crate / "Cargo.toml")] + (
            ["--offline"] if offline or sandbox else []
        )
        if sub == "test":
            cmd += ["--lib", "--no-fail-fast", *(["--", *test_args] if test_args else [])]
        cwd = None
        if sandbox:
            # the sandbox has no network: resolve and download first, compile nothing
            if not offline:
                fetch = [cargo, "fetch", "--manifest-path", str(crate / "Cargo.toml")]
                try:
                    got = subprocess.run(fetch, capture_output=True, text=True, timeout=timeout)
                except subprocess.TimeoutExpired:
                    run.status, run.reason = "failed", f"cargo fetch timed out after {timeout:g}s"
                    return run
                if got.returncode:
                    run.status, run.returncode, run.stderr = "ran", got.returncode, got.stderr
                    return run
            reads = _sandbox_reads(deps, deps_root)
            cmd = sandbox_mod.wrap(cmd, tmp, allow_read=reads, allow_write=[tdir])
            cwd = str(tmp)
        _exec(cmd, sub, timeout, run, cwd=cwd)
        return run
    finally:
        if keep:
            run.scratch_dir = str(tmp)
        else:
            shutil.rmtree(tmp, ignore_errors=True)


def cargo_failure(run: CargoRun, errors: list[dict[str, Any]]) -> str | None:
    """Reason when cargo failed without a rustc error (dependency resolution, manifest, offline)."""
    if run.returncode and not errors and not has_test_output(run):
        tail = "\n".join(run.stderr.strip().splitlines()[-8:])
        return f"cargo exited {run.returncode}: {tail}"
    return None


def run_check(
    modules: list[CheckModule],
    *,
    deps_from: str | None = None,
    offline: bool = False,
    timeout: float = 300,
    target_dir: str | None = None,
    keep: bool = False,
    deps_root: str | Path | None = None,
    allow_build_scripts: bool = False,
    sandbox: bool = False,
    allow_unvetted_deps: bool | None = None,
) -> dict[str, Any]:
    """Run `cargo check` over `modules`; a missing cargo is status "skipped", never success.

    `deps_root` confines `--deps-from` path dependencies (see `read_dependencies`); the MCP server
    sets it.
    """
    result: dict[str, Any] = {
        "available": False,
        "version": None,
        "status": "skipped",
        "reason": None,
        "offline": offline,
        "errors": 0,
        "warnings": 0,
        "errors_by_category": {},
        "diagnostics": [],
        "scratch_dir": None,
        "dependencies": "none",
        "notes": [],
    }
    if modules:
        run = run_cargo(
            modules, "check", deps_from=deps_from, offline=offline, timeout=timeout,
            target_dir=target_dir, keep=keep, deps_root=deps_root,
            allow_build_scripts=allow_build_scripts, sandbox=sandbox,
            allow_unvetted_deps=allow_unvetted_deps,
        )  # fmt: skip
    else:
        run = CargoRun(
            "ran", "nothing to compile", tool_version("cargo"), shutil.which("cargo") is not None, 0
        )
    result.update(
        available=run.available,
        version=run.version,
        reason=run.reason,
        scratch_dir=run.scratch_dir,
        dependencies=run.deps_source,
        notes=run.notes,
    )
    if run.status != "ran":
        result["status"] = run.status
        return result
    errors = diagnostics_from(run.messages, modules, run.names)
    warnings = sum(1 for m in run.messages if m["message"].get("level") == "warning")
    result.update(
        errors=len(errors),
        warnings=warnings,
        diagnostics=errors,
        errors_by_category=dict(sorted(Counter(e["category"] for e in errors).items())),
    )
    if errors:
        result["status"] = "errors"
    elif (failure := cargo_failure(run, errors)) is not None:
        result.update(status="failed", reason=failure)
    else:
        result["status"] = "ok"
    return result
