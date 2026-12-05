"""`python2rust done UNIT`: run the ladder rungs the chosen output tier needs and judge one unit.

The whole project is translated again (with the stored patch overlay, so imports between units
resolve); the unit is compiled with the units it imports and the tests that import it, and only the
unit's own files are judged. Nothing is recorded here: the
caller stores the result in state.json when `missing` is empty.
"""

from __future__ import annotations

import re
import shlex
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

from python2rust.cli import ops
from python2rust.verify import ladder
from python2rust.verify.check import CheckModule, map_line
from python2rust.workflow import project as scoping

TIER_RUNGS = {
    "draft": ("check",),
    "verified": ("check", "equiv"),
    "production": ("check", "clippy", "test", "equiv"),
}


def rungs_for(
    a: dict[str, Any], *, run_python: bool = False, unit_id: str = "UNIT"
) -> tuple[str, list[str], list[dict[str, str]]]:
    """(highest ladder level to run, required rungs, rungs that cannot be verified and why).

    The equivalence rung executes the user's Python, so it needs both the user's answer
    (`run_python=yes`, planning consent) and `run_python`, the `--run-python` flag of this very run.
    """
    required, not_verified = [], []
    for r in TIER_RUNGS[a["output_tier"]]:
        if r != "equiv":
            required.append(r)
        elif "equiv" not in ladder.LEVELS:
            not_verified.append({"rung": r, "reason": "this python2rust has no equivalence rung"})
        elif a["run_python"] != "yes":
            not_verified.append(
                {"rung": r, "reason": "you did not allow running your Python (run_python=no)"}
            )
        elif not run_python:
            cmd = f"python2rust done {shlex.quote(unit_id)} --project . --run-python --json"
            not_verified.append(
                {
                    "rung": r,
                    "reason": "not run: it executes your Python and needs the --run-python flag on "
                    f"this run; to verify equivalence run `{cmd}`",
                    "command": cmd,
                }
            )
        else:
            required.append(r)
    level = max(required, key=ladder.LEVELS.index)
    return level, required, not_verified


def _equiv_options(a: dict[str, Any], config: str | None, root: Path) -> Any:
    from python2rust.agent import agents
    from python2rust.verify.equiv import EquivOptions
    from python2rust.verify.equiv.compare import load_profile

    judge = a["equivalence"] == "functional-judge"
    backend = (
        agents.make_backend(
            a["backend"], command=a["agent_cmd"], model=a["model"] or None, timeout=120
        )
        if judge
        else None
    )
    return EquivOptions(
        compare="strict" if a["equivalence"] == "strict" else "functional",
        profile=load_profile(config),
        backend=backend,
        judge_cache=root / ".python2rust" / "cache" / "judge",
    )


_STUB_CALL = re.compile(r"\b(?:todo|unimplemented)!\s*\(")
_STUB_ID = re.compile(r'\s*"python2rust (t[0-9a-f]+) ')


def todo_findings(module: CheckModule) -> list[dict[str, Any]]:
    """Every `todo!()`/`unimplemented!()` call in a unit's final Rust and every open core todo.

    Nothing is attributed to a function first: a class, a module-level constant, an import-driven
    item or a bare `py2rs_todo_*` stub counts exactly like a todo inside a function body.
    """
    from python2rust.agent.patches import strip_noise

    by_id = {t["id"]: t for t in module.todos}
    found: dict[str, dict[str, Any]] = {}
    clean = strip_noise(module.rust)  # same length as the text: offsets line up
    for m in _STUB_CALL.finditer(clean):
        rust_line = clean.count("\n", 0, m.start()) + 1
        sid = _STUB_ID.match(module.rust, m.end())
        tid = sid.group(1) if sid else None
        todo = by_id.get(tid or "")
        line = todo["line"] if todo else None
        if line is None and module.source_map and (e := map_line(module.source_map, rust_line)):
            line = e["py_line"]
        found[tid or f"rust:{rust_line}"] = {"id": tid, "line": line, "rust_line": rust_line}
    for t in module.todos:
        if t.get("state", "open") != "patched" and t["id"] not in found:
            found[t["id"]] = {"id": t["id"], "line": t["line"], "rust_line": t["rust_line"]}
    return [
        {"rung": "todo", "file": module.name, **f,
         "reason": "a todo!() is left" + (f" ({t['kind']})" if (t := by_id.get(f["id"] or "")) else "")}
        for f in sorted(found.values(), key=lambda f: (f["line"] or 0, f["rust_line"]))
    ]  # fmt: skip


# stored fixes the translation did not splice, and why: each leaves its function unported
_NOT_APPLIED = {
    "not-applied-unverified": "was stored but never verified (`port` fixes compile and nothing more)",
    "tampered": "no longer matches the hash recorded when it was stored",
    "rejected-by-gate": "now fails the anti-cheat gate",
}


def patch_findings(entry: dict[str, Any], unit_id: str) -> list[dict[str, Any]]:
    """A unit with a stored fix that is not in its Rust is not done: say which, and how to promote it.

    An unverified fix is promoted by sending it through the whole `apply` pipeline (the project's
    tests, equivalence where it applies, the gate); `done` itself accepts nothing it did not run.
    """
    out = []
    for p in entry.get("patches", ()):
        if p["status"] not in _NOT_APPLIED:
            continue
        cmd = shlex.join(
            ["python2rust", "apply", p["todo_id"], "--patch", f".python2rust/patches/{p['todo_id']}.rs",
             "--unit", unit_id, "--project", ".", "--config", "python2rust.toml", "--json"]
        )  # fmt: skip
        out.append(
            {
                "rung": "patches", "file": entry["file"], "id": p["todo_id"], "line": None,
                "reason": f"the stored fix {p['todo_id']} {_NOT_APPLIED[p['status']]}: run "
                f"`{cmd}` (add --run-python or --no-equiv as the project's answers say), or delete it",
            }
        )  # fmt: skip
    return out


def _function_notes(fl: dict[str, Any], rung: str) -> list[str]:
    out = []
    for fn in fl["functions"]:
        if fn["rungs"].get(rung) == "fail":
            msg = "; ".join(fn["messages"][:2]) or "failed"
            out.append(f"{fn['function']}: {msg}")
    return out[:5]


def texts_of(sources: list[Any]) -> dict[str, str]:
    return {s.display: s.text or "" for s in sources}


def unhealed_not_clean(entry: dict[str, Any], python: str) -> list[str]:
    """The items the core counts not clean, minus those with a TODO of their own (reported as `todo`)
    and those an accepted patch has since replaced.

    The core cannot see patches: after a stored fix replaces a TODO, its item is still listed.
    An item is healed when a patched TODO sits in it (found through the source map) or a
    function-body patch was applied to the Python function of that name.
    """
    from python2rust.agent.patches import py_function_ids
    from python2rust.verify.check import map_line

    healed: set[str] = set()
    smap = sorted(entry.get("source_map") or [], key=lambda e: e["rust_line"])
    for t in entry["todos"]:
        # a patched TODO healed its item; an open one is already reported as a `todo` finding
        if smap and (hit := map_line(smap, t["rust_line"])):
            healed.add(str(hit.get("item") or ""))
    names = {**py_function_ids(python), **py_function_ids(python, entry.get("file"))}
    for p in entry.get("patches", ()):
        if p["status"] == "applied" and p["todo_id"] in names:
            healed.add(names[p["todo_id"]]["name"].split(".")[-1])
    return [i for i in entry.get("not_clean", ()) if i not in healed]


def verify_unit(
    root: Path,
    plan: dict[str, Any],
    unit: dict[str, Any],
    a: dict[str, Any],
    *,
    run_python: bool = False,
    accept_not_clean: bool = False,
    **cargo: Any,
) -> dict[str, Any]:
    level, required, not_verified = rungs_for(a, run_python=run_python, unit_id=unit["id"])
    config = root / "python2rust.toml"
    config_path = str(config) if config.is_file() else None
    # the whole project is translated together (imports between units resolve, tests are found);
    # what is compiled and run is the unit, what it imports and the tests that import it
    with scoping.open_unit(root, plan, unit) as scope:
        sources = scope.sources
        entries = ops.run_translate(
            sources, config_path, project=str(root), builtin_errors=ops.WORKFLOW_BUILTIN_ERRORS
        )
    keep = scoping.compile_scope(sources, entries, scope.own)
    modules = ops.modules_for([sources[i] for i in keep], [entries[i] for i in keep])
    manifest = root / "rust" / a["crate_name"] / "Cargo.toml"
    cargo.setdefault("deps_from", str(manifest) if manifest.is_file() else None)
    equiv = None
    if "equiv" in required:
        from python2rust.cli.main import RUN_PYTHON_WARNING

        print(RUN_PYTHON_WARNING, file=sys.stderr)  # a safety notice, shown even with --quiet
        equiv = _equiv_options(a, config_path, root)
    # The equivalence rung loads the Python file by name, which only works for a path that exists
    # from the current directory: give it absolute names (so sibling imports resolve whatever the
    # cwd is) and map the results back to project-relative ones.
    checked = [replace(m, name=str(root / m.name)) for m in modules] if equiv else modules
    result = ladder.verify_units(checked, level, equiv=equiv, **cargo)
    for fl in result["files"]:
        fl["file"] = Path(fl["file"]).relative_to(root).as_posix() if equiv else fl["file"]

    own = set(unit["files"])
    missing: list[dict[str, Any]] = []
    caveats: list[str] = []
    review: list[dict[str, Any]] = []
    rungs: dict[str, str] = {}
    for e in entries:
        if e["file"] not in own:
            continue
        if e["status"] in ("error", "internal_error"):
            missing.append(
                {
                    "rung": "translate",
                    "file": e["file"],
                    "reason": e["error"] or "translation failed",
                }
            )
        review += [
            {
                "id": t["id"],
                "file": e["file"],
                "line": t["line"],
                "reason": t["review_reason"],
                "state": t["state"],
            }
            for t in e["todos"]
            if t["needs_review"]
        ]
    for e in entries:
        if e["file"] in own:
            missing += patch_findings(e, unit["id"])
    for mod in modules:
        if mod.name in own:
            missing += todo_findings(mod)
    texts = texts_of(sources)
    for e in entries:
        if e["file"] not in own:
            continue
        for item in unhealed_not_clean(e, texts.get(e["file"], "")):
            finding = {
                "rung": "not-clean",
                "file": e["file"],
                "id": None,
                "line": None,
                "reason": f"{item} is not clean: the translator reports a TODO, drift or behaviour it "
                "does not enforce there (see `translate --json`: not_clean, drift, todos)",
            }
            if accept_not_clean:
                caveats.append(f"{finding['file']}: {item} accepted although it is not clean")
            else:
                missing.append(finding)
    judged_files = {f["file"] for f in result["files"]}
    for f in sorted(own - judged_files - {m["file"] for m in missing}):
        if scoping.is_blank(texts[f]):
            caveats.append(f"{f}: empty module, nothing to translate")
        else:
            missing.append(
                {"rung": "translate", "file": f, "reason": "the translation produced no Rust"}
            )
    for fl in (f for f in result["files"] if f["file"] in own):
        for fn in fl["functions"]:
            if fn.get("equiv") == "passed-judged":
                review.append({"id": None, "file": fl["file"], "line": fn["py_line"], "state": "judged",
                               "reason": f"{fn['function']} is equivalent only by the judge's verdict"})  # fmt: skip
        for rung in required:
            r = fl["rungs"].get(rung) or {"status": "unverified", "detail": "rung did not run"}
            status = r["status"]
            rungs[rung] = status if rungs.get(rung, "pass") == "pass" else rungs[rung]
            if status == "pass":
                continue
            if status == "skipped" and rung == "equiv":
                caveats.append(f"{fl['file']}: equivalence not applicable ({r['detail']})")
            elif status == "skipped" and rung == "test" and not unit["tests"]:
                caveats.append(f"{fl['file']}: no tests exist for this unit ({r['detail']})")
            else:
                reason = r["detail"] or "; ".join(_function_notes(fl, rung)) or f"rung is {status}"
                notes = _function_notes(fl, rung)
                missing.append(
                    {
                        "rung": rung,
                        "file": fl["file"],
                        "status": status,
                        "reason": reason,
                        "details": notes,
                    }
                )
    judged_own = bool(own & judged_files)
    for rung in required:
        rungs.setdefault(rung, "unverified" if judged_own else "skipped")
    return {
        "level": level, "required_rungs": required, "rungs": rungs, "missing": missing,
        "not_verified": not_verified, "caveats": sorted(caveats),
        "review_pending": sorted(review, key=lambda r: (r["file"], r["line"] or 0, r["id"] or "")),
    }  # fmt: skip
