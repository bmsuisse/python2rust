"""`check`: compile the generated Rust in a scratch crate and report errors by category.

The scratch crate is a throwaway workspace of its own, so it never touches the user's project.
Each translated file becomes one module (`m000`, `m001`, ...). rustc keeps going past a broken
module, so a single `cargo check` covers a whole corpus.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from python2rust.errors import UsageError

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


def read_dependencies(cargo_toml: str) -> dict[str, Any]:
    """Return the `[dependencies]` table of a Cargo.toml (or `[workspace.dependencies]` for a root).

    `workspace = true` entries are resolved against the workspace table, and relative `path`
    dependencies are made absolute so they still resolve from the scratch crate.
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
    return deps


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
    names = [f"m{i:03d}" for i in range(len(modules))]
    lib = ["#![allow(unused, dead_code, unreachable_code, non_snake_case, non_camel_case_types)]"]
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


def locate(module: CheckModule, rust_line: int, defs: dict[str, int]) -> dict[str, Any]:
    """Map a Rust line to a Python line: through a todo!() it sits in, else the enclosing item."""
    lo, hi = _TODO_WINDOW
    for t in module.todos:
        if t["rust_line"] + lo <= rust_line <= t["rust_line"] + hi:
            return {"python_line": t["line"], "mapped_by": "todo", "todo_id": t["id"]}
    lines = module.rust.splitlines()
    for i in range(min(rust_line, len(lines)) - 1, -1, -1):
        m = _ITEM.match(lines[i])
        if m and (name := m.group(1) or m.group(2)) in defs:
            return {"python_line": defs[name], "mapped_by": "item", "todo_id": None}
    return {"python_line": None, "mapped_by": None, "todo_id": None}


def _parse_cargo_json(
    stdout: str, modules: list[CheckModule], names: list[str]
) -> tuple[list[dict[str, Any]], int]:
    by_file = {f"src/{n}.rs": (n, m) for n, m in zip(names, modules, strict=True)}
    defs = {n: _python_defs(m.python) for n, m in zip(names, modules, strict=True)}
    errors: list[dict[str, Any]] = []
    warnings = 0
    for raw in stdout.splitlines():
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        if msg.get("reason") != "compiler-message":
            continue
        d = msg["message"]
        if d.get("level") == "warning":
            warnings += 1
            continue
        if d.get("level") not in ("error", "error: internal compiler error"):
            continue
        if d["message"].startswith(("aborting due to", "could not compile")):
            continue
        code = (d.get("code") or {}).get("code")
        span = next((s for s in d.get("spans", []) if s.get("is_primary")), None)
        mod_name, module = by_file.get(span["file_name"] if span else "", (None, None))
        where = {"python_line": None, "mapped_by": None, "todo_id": None}
        if module and span and mod_name:
            where = locate(module, span["line_start"], defs[mod_name])
        errors.append(
            {
                "file": module.name if module else None,
                "rust_file": span["file_name"] if span else None,
                "rust_line": span["line_start"] if span else None,
                "rust_col": span["column_start"] if span else None,
                "code": code,
                "category": categorize(code),
                "message": d["message"],
                **where,
            }
        )
    errors.sort(
        key=lambda e: (e["file"] or "", e["rust_line"] or 0, e["rust_col"] or 0, e["code"] or "")
    )
    return errors, warnings


def tool_version(tool: str) -> str | None:
    exe = shutil.which(tool)
    if exe is None:
        return None
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=20)
    except OSError, subprocess.SubprocessError:
        return None
    return out.stdout.strip() or None


def _cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(base) / "python2rust" / "check-target"


def run_check(
    modules: list[CheckModule],
    *,
    deps_from: str | None = None,
    offline: bool = False,
    timeout: float = 300,
    target_dir: str | None = None,
    keep: bool = False,
) -> dict[str, Any]:
    """Run `cargo check` over `modules`; never raises for a missing cargo (status "skipped")."""
    deps = read_dependencies(deps_from) if deps_from else {}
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
    }
    cargo = shutil.which("cargo")
    if cargo is None:
        result["reason"] = (
            "cargo was not found on PATH; install Rust (https://rustup.rs) to compile-check"
        )
        return result
    result.update(available=True, version=tool_version("cargo"))
    if not modules:
        result.update(status="ok", reason="nothing to compile")
        return result
    tmp = Path(tempfile.mkdtemp(prefix="python2rust-check-"))
    try:
        crate = tmp / "crate"
        names = write_scratch_crate(crate, modules, deps)
        tdir = Path(target_dir) if target_dir else _cache_dir()
        tdir.mkdir(parents=True, exist_ok=True)
        cmd = [cargo, "check", "--message-format=json", "--color=never", "--target-dir", str(tdir)]
        cmd += ["--manifest-path", str(crate / "Cargo.toml")] + (["--offline"] if offline else [])
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            result.update(status="failed", reason=f"cargo check timed out after {timeout:g}s")
            return result
        errors, warnings = _parse_cargo_json(proc.stdout, modules, names)
        result.update(
            errors=len(errors),
            warnings=warnings,
            diagnostics=errors,
            errors_by_category=dict(sorted(Counter(e["category"] for e in errors).items())),
        )
        if errors:
            result["status"] = "errors"
        elif proc.returncode == 0:
            result["status"] = "ok"
        else:  # cargo failed without a rustc error: dependency resolution, manifest, offline cache
            tail = "\n".join(proc.stderr.strip().splitlines()[-8:])
            result.update(status="failed", reason=f"cargo exited {proc.returncode}: {tail}")
        return result
    finally:
        if keep:
            result["scratch_dir"] = str(tmp)
        else:
            shutil.rmtree(tmp, ignore_errors=True)
