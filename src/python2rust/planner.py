"""`python2rust plan`: porting units in dependency order. Static analysis only (`ast`, never import).

Modules become nodes of the import graph; strongly connected components (import cycles) become one
unit; units are ordered leaves first and, within a level, easy first.
"""

from __future__ import annotations

import ast
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from python2rust import __version__, inputs, ops
from python2rust._core import core_name
from python2rust.errors import SCHEMA_VERSION, UsageError
from python2rust.interview import review_patterns as default_patterns
from python2rust.staticscan import ModuleFacts, scan

_TEST_FILE = re.compile(r"^(test_.+|.+_test)\.py$")
_TEST_DIRS = {"tests", "test"}


@dataclass
class Mod:
    name: str
    rel: str  # posix path below the project root
    text: str
    tree: ast.Module
    is_pkg: bool
    facts: ModuleFacts


@dataclass
class TestFile:
    rel: str
    names: set[str]


def _chain(base: Path) -> list[str]:
    """Package names of `base` and its parents while they hold an __init__.py (outermost first)."""
    out: list[str] = []
    while (base / "__init__.py").exists() and base != base.parent:
        out.append(base.name)
        base = base.parent
    return out[::-1]


def dotted_name(file: Path, base: Path) -> tuple[str, bool]:
    parts = list(file.relative_to(base).with_suffix("").parts)
    is_pkg = parts[-1] == "__init__"
    if is_pkg:
        parts.pop()
    return ".".join([*_chain(base), *parts]), is_pkg


def _base_of(path: Path) -> Path:
    return path if path.is_dir() else path.parent


def _import_targets(
    imports: list[tuple[str, int, tuple[str, ...]]], name: str, is_pkg: bool, known: set[str]
) -> set[str]:
    """Known module names a module depends on. `from pkg import sub` depends on `pkg.sub` only."""
    out: set[str] = set()
    pkg = name if is_pkg else name.rpartition(".")[0]
    for module, level, names in imports:
        if level:
            anchor = pkg
            for _ in range(level - 1):
                anchor = anchor.rpartition(".")[0]
            module = f"{anchor}.{module}" if module and anchor else (module or anchor)
        if not names:  # `import a.b.c`: the deepest known prefix
            parts = module.split(".")
            hit = next(
                (p for i in range(len(parts), 0, -1) if (p := ".".join(parts[:i])) in known), None
            )
            if hit:
                out.add(hit)
            continue
        subs = {f"{module}.{n}" if module else n for n in names} & known
        out |= subs
        if module in known and len(subs) < len(names):
            out.add(module)
    out.discard(name)
    return out


# --- discovery ----------------------------------------------------------------------------------


def _read_tree(src: inputs.Source) -> tuple[ast.Module | None, str | None]:
    if src.text is None:
        return None, src.read_error
    try:
        return ast.parse(src.text, filename=src.display), None
    except (SyntaxError, ValueError) as exc:
        return None, f"cannot parse: {exc}"


def discover(
    root: Path, scope: list[Path], keep: list[str]
) -> tuple[dict[str, Mod], list[TestFile], list[str], list[dict[str, str]], list[str]]:
    """(modules in scope, test files, kept-Python module names, unparsable files, warnings)."""
    mods: dict[str, Mod] = {}
    unparsable: list[dict[str, str]] = []
    warnings: list[str] = []
    for path in scope:
        if not path.resolve().is_relative_to(root):
            raise UsageError(f"{path} is outside the project root {root}")
        base = _base_of(path.resolve())
        for src in inputs.collect([str(path)]):
            file = Path(src.display).resolve()
            rel = file.relative_to(root)
            if (
                _TEST_FILE.match(file.name)
                or file.name == "conftest.py"
                or _TEST_DIRS & set(rel.parts[:-1])
            ):
                continue
            tree, err = _read_tree(src)
            if tree is None or src.text is None:
                unparsable.append({"file": rel.as_posix(), "error": err or "unreadable"})
                continue
            name, is_pkg = dotted_name(file, base)
            if name in mods:
                warnings.append(
                    f"module {name!r} found twice; keeping {mods[name].rel}, ignoring {rel.as_posix()}"
                )
                continue
            mods[name] = Mod(name, rel.as_posix(), src.text, tree, is_pkg, ModuleFacts())
    local = frozenset(n.partition(".")[0] for n in mods)
    for m in mods.values():
        m.facts = scan(m.tree, m.text, local)
    kept = sorted(n for n, m in mods.items() if any(_keeps(k, n, m.rel) for k in keep))
    tests = _find_tests(root, set(mods))
    return mods, tests, kept, unparsable, warnings


def _keeps(entry: str, name: str, rel: str) -> bool:
    e = entry.strip().strip("/")
    return bool(e) and (
        name == e
        or name.startswith(e + ".")
        or rel == e
        or rel.startswith(e + "/")
        or rel == e + ".py"
    )


def _find_tests(root: Path, known: set[str]) -> list[TestFile]:
    try:
        sources = inputs.collect([str(root)])
    except UsageError:
        return []
    out: list[TestFile] = []
    for src in sources:
        file = Path(src.display).resolve()
        if not _TEST_FILE.match(file.name):
            continue
        tree, _ = _read_tree(src)
        if tree is None:
            continue
        base = file.parent
        while (base / "__init__.py").exists() and base != root:
            base = base.parent
        name, is_pkg = dotted_name(file, base)
        imports = scan(tree, src.text or "").imports
        out.append(
            TestFile(
                file.relative_to(root).as_posix(),
                _import_targets(imports, name, is_pkg, known),
            )
        )
    return sorted(out, key=lambda t: t.rel)


# --- graph --------------------------------------------------------------------------------------


def tarjan(graph: dict[str, set[str]]) -> list[list[str]]:
    """Strongly connected components, dependencies first (iterative, so deep graphs are safe)."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on: set[str] = set()
    out: list[list[str]] = []
    for start in sorted(graph):
        if start in index:
            continue
        work = [(start, iter(sorted(graph[start])))]
        index[start] = low[start] = len(index)
        stack.append(start)
        on.add(start)
        while work:
            node, it = work[-1]
            for nxt in it:
                if nxt not in index:
                    index[nxt] = low[nxt] = len(index)
                    stack.append(nxt)
                    on.add(nxt)
                    work.append((nxt, iter(sorted(graph[nxt]))))
                    break
                if nxt in on:
                    low[node] = min(low[node], index[nxt])
            else:
                work.pop()
                if work:
                    parent = work[-1][0]
                    low[parent] = min(low[parent], low[node])
                if low[node] == index[node]:
                    comp = []
                    while True:
                        w = stack.pop()
                        on.discard(w)
                        comp.append(w)
                        if w == node:
                            break
                    out.append(sorted(comp))
    return out


def unit_id(names: list[str]) -> str:
    return (
        names[0]
        if len(names) == 1
        else "+".join(names)
        if len(names) <= 3
        else f"{names[0]}+{len(names) - 1}more"
    )


# --- scoring ------------------------------------------------------------------------------------


def difficulty(u: dict[str, Any]) -> dict[str, Any]:
    cov, risk = u["coverage"], u["risk"]
    parts: list[tuple[int, str]] = [
        (min(20, u["size"]["lines"] // 40), f"{u['size']['lines']} lines")
    ]
    if cov["no_todo_pct"] is not None and cov["no_todo_pct"] < 100:
        miss = round(100 - cov["no_todo_pct"])
        parts.append((miss * 3 // 10, f"{miss}% of the estimated functions need hand work"))
    if u["async_functions"]:
        parts.append((8, f"{u['async_functions']} async function(s)"))
    if u["try_blocks"] or u["exception_classes"]:
        n = min(10, 2 * u["try_blocks"] + 2 * len(u["exception_classes"]))
        parts.append(
            (
                n,
                f"exceptions: {u['try_blocks']} try block(s), {len(u['exception_classes'])} exception class(es)",
            )
        )
    if risk["dynamic"]:
        parts.append(
            (min(20, 7 * len(risk["dynamic"])), "dynamic features: " + ", ".join(risk["dynamic"]))
        )
    if risk["io"]:
        parts.append((min(9, 3 * len(risk["io"])), "I/O: " + ", ".join(risk["io"])))
    if risk["areas"]:
        parts.append((min(12, 4 * len(risk["areas"])), "review areas: " + ", ".join(risk["areas"])))
    if risk["cycle"]:
        parts.append((10, f"import cycle of {len(u['modules'])} modules"))
    if u["depends_on_python"]:
        parts.append((6, "imports Python that stays Python: " + ", ".join(u["depends_on_python"])))
    score = min(100, sum(n for n, _ in parts))
    level = "easy" if score < 25 else "medium" if score < 55 else "hard"
    return {"score": score, "level": level, "reasons": [r for n, r in parts if n > 0]}


# --- the plan -----------------------------------------------------------------------------------


def _patterns(config: Any, areas: list[str]) -> list[re.Pattern[str]]:
    raw = getattr(config, "review_patterns", None) or default_patterns(areas)
    out = []
    for p in raw if isinstance(raw, list | tuple) else ():
        if isinstance(p, str):
            try:
                out.append(re.compile(p))
            except re.error:
                continue
    return out


def _coverage(
    mods: list[Mod], entries: dict[str, dict[str, Any]], pats: list[re.Pattern[str]]
) -> tuple[dict[str, Any], list[str]]:
    keys = ("functions_total", "functions_clean", "models_total", "models_clean", "todo_count")
    tot = dict.fromkeys(keys, 0)
    review: list[dict[str, Any]] = []
    errors: list[str] = []
    for m in mods:
        e = entries[m.rel]
        for k in keys:
            tot[k] += e["stats"].get(k, 0)
        if e["status"] in ("error", "internal_error"):
            errors.append(f"{m.rel}: {e['error'] or 'translation failed'}")
        review += [
            {
                "id": t["id"],
                "file": m.rel,
                "line": t["line"],
                "kind": t["kind"],
                "reason": t["review_reason"],
            }
            for t in e["todos"]
            if t["needs_review"]
        ]
    whole = tot["functions_total"] + tot["models_total"]
    pct = (
        round(100.0 * (tot["functions_clean"] + tot["models_clean"]) / whole, 1) if whole else None
    )
    cov = {
        "functions_total": tot["functions_total"], "functions_no_todo": tot["functions_clean"],
        "models_total": tot["models_total"], "models_no_todo": tot["models_clean"],
        "todo_count": tot["todo_count"], "no_todo_pct": pct,
        "needs_review_todos": sorted(review, key=lambda r: (r["file"], r["line"], r["id"])),
        "translate_errors": errors,
    }  # fmt: skip
    hits = sorted({p.pattern for m in mods for p in pats if p.search(m.text)})
    return cov, hits


def build_plan(
    root: Path, scope: list[Path], answers: dict[str, Any], config_path: str | None
) -> dict[str, Any]:
    """The plan document for `scope` (paths below `root`); writes nothing."""
    mods, tests, kept, unparsable, warnings = discover(root, scope, answers.get("keep_python", []))
    in_scope = {n: m for n, m in mods.items() if n not in kept}
    known = set(mods)
    deps = {n: _import_targets(m.facts.imports, n, m.is_pkg, known) for n, m in mods.items()}
    graph = {n: deps[n] - set(kept) for n in in_scope}
    comps = tarjan(graph)
    comp_of = {n: i for i, c in enumerate(comps) for n in c}
    entries = {
        e["file"]: e
        for e in ops.run_translate(
            [inputs.Source(m.rel, Path(m.rel).name, m.text) for m in in_scope.values()],
            config_path, fmt=False, project=None,
        )
    }  # fmt: skip
    config = ops.load_config(config_path, fmt=False)
    pats = _patterns(config, answers.get("review_areas", []))
    wanted_areas = set(answers.get("review_areas", [])) if "review_areas" in answers else None
    levels: list[int] = []
    units: list[dict[str, Any]] = []
    for i, comp in enumerate(comps):
        ms = [in_scope[n] for n in comp]
        dep_idx = {comp_of[d] for n in comp for d in graph[n]} - {i}
        levels.append(1 + max((levels[j] for j in dep_idx), default=-1))
        cov, hits = _coverage(ms, entries, pats)
        f = [m.facts for m in ms]
        areas = sorted({a for x in f for a in x.areas if wanted_areas is None or a in wanted_areas})
        names = set(comp)
        u: dict[str, Any] = {
            "id": unit_id(comp), "level": levels[i], "modules": comp,
            "files": sorted(m.rel for m in ms),
            "depends_on": sorted(unit_id(comps[j]) for j in dep_idx),
            "depends_on_python": sorted({d for n in comp for d in deps[n] if d in kept}),
            "size": {
                "lines": sum(x.lines for x in f), "functions": sum(x.functions for x in f),
                "classes": sum(x.classes for x in f),
            },
            "async_functions": sum(x.async_functions for x in f),
            "try_blocks": sum(x.try_blocks for x in f),
            "except_handlers": sum(x.except_handlers for x in f),
            "exception_classes": sorted({c for x in f for c in x.exception_classes}),
            "third_party": sorted({t for x in f for t in x.third_party}),
            "stdlib": sorted({t for x in f for t in x.stdlib}),
            "tests": sorted(t.rel for t in tests if t.names & names),
            "coverage": cov,
            "risk": {
                "areas": areas, "dynamic": sorted({d for x in f for d in x.dynamic}),
                "io": sorted({d for x in f for d in x.io}), "review_pattern_hits": hits,
                "cycle": len(comp) > 1,
            },
        }  # fmt: skip
        u["difficulty"] = difficulty(u)
        units.append(u)
    units.sort(key=lambda u: (u["level"], u["difficulty"]["score"], u["id"]))
    for n, u in enumerate(units, 1):
        u["order"] = n
    stub = core_name() == "stub"
    if stub:
        warnings.append(
            "coverage numbers come from the bundled test stub, not the real translator: a placeholder"
        )
    pct = [u["coverage"]["no_todo_pct"] for u in units if u["coverage"]["no_todo_pct"] is not None]
    return {
        "schema_version": SCHEMA_VERSION, "command": "plan", "version": __version__,
        "ok": not unparsable,
        "sources": sorted(p.resolve().relative_to(root).as_posix() or "." for p in scope),
        "core": {"name": core_name(), "is_stub": stub},
        "summary": {
            "modules": len(in_scope), "units": len(units),
            "cycles": sum(len(c) > 1 for c in comps), "files_unparsable": len(unparsable),
            "tests_found": sum(bool(u["tests"]) for u in units), "kept_python": len(kept),
            "estimated_no_todo_pct": round(sum(pct) / len(pct), 1) if pct else None,
        },
        "cycles": [c for c in comps if len(c) > 1],
        "order": [u["id"] for u in units], "units": units,
        "kept_python": kept, "unparsable": unparsable,
        "third_party": sorted({t for u in units for t in u["third_party"]}),
        "files_sha256": {
            m.rel: hashlib.sha256(m.text.encode()).hexdigest() for m in sorted(in_scope.values(), key=lambda m: m.rel)
        },
        "warnings": warnings,
    }  # fmt: skip
