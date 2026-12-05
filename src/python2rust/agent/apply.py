"""`apply`: store an agent's fix for one TODO, behind the anti-cheat gate and the ladder."""

from __future__ import annotations

import json
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from typing import Any

from python2rust.agent.patches import (
    STATE_DIR,
    PatchStore,
    SpliceError,
    check_id,
    constant_body_violations,
    constant_body_warnings,
    function_span,
    gate,
    gate_allowlist,
    index_lookup,
    py_function_ids,
    replace_function_body,
    sha,
    splice,
)
from python2rust.agent.review import apply_floor
from python2rust.cli import inputs, ops
from python2rust.errors import EXIT_COMPILE, EXIT_FINDINGS, EXIT_OK, UsageError
from python2rust.verify import ladder, testrun
from python2rust.verify.check import CheckModule
from python2rust.workflow import project as scoping


def _doc(todo_id: str, status: str, code: int, **fields: Any) -> tuple[dict[str, Any], int]:
    base: dict[str, Any] = {
        "file": None,
        "function": None,
        "gate": {"passed": None, "violations": [], "allowed": [], "warnings": []},
        "verification": None,
        "patch_path": None,
        "reason": None,
        "verified_level": None,
        "equiv": {"status": "not-run"},
    }
    return ops.envelope(
        "apply", ok=code == EXIT_OK, todo_id=todo_id, status=status, **{**base, **fields}
    ), code


def _meta(todo: dict[str, Any], src: Any, author: str, rungs: dict[str, Any]) -> dict[str, Any]:
    return {
        "python_snippet_sha256": sha(todo["python_snippet"]),
        "file": src.display,
        "code": todo["code"],
        "author": author,
        "verified_level": "check",
        "fmt": rungs.get("fmt"),
    }


def _test_failure(tested: dict[str, Any]) -> str:
    named = [
        f"{t['test']}" + (f" [{t['py_id']}]" if t["py_id"] else "") + f": {t['message']}"
        for t in tested["failed"][:3]
    ]
    return "; ".join(named) or tested["detail"] or "unknown"


ROOTS_FILE = "roots.json"


def remember_roots(root: Path, sources: list[Any]) -> None:
    """Remember the directories `translate` was given, so `apply ID` can translate the whole
    project (and run every test that uses the patched module), not only the file holding the TODO."""
    found = {s.root for s in sources if s.root}
    if not found:
        return
    path = root / STATE_DIR / "cache" / ROOTS_FILE
    known = _read_roots(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"roots": sorted({*known, *found})}, indent=1) + "\n", "utf-8")


def _read_roots(path: Path) -> list[str]:
    if not path.exists():
        return []
    try:
        roots = json.loads(path.read_text(encoding="utf-8"))["roots"]
        if not isinstance(roots, list):
            raise TypeError("`roots` is not a list")
        return [str(r) for r in roots]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise UsageError(
            f"{path} is unreadable or corrupt ({exc}); delete it and re-run translate -o DIR"
        ) from exc


def project_root_of(root: Path, file: str) -> str | None:
    """The outermost remembered translate directory that contains `file` (None: it was a lone file)."""
    here = Path(file).resolve()
    inside = [
        r
        for r in _read_roots(root / STATE_DIR / "cache" / ROOTS_FILE)
        if Path(r).is_dir() and here.is_relative_to(Path(r).resolve())
    ]
    return min(inside, key=lambda r: len(Path(r).resolve().parts), default=None)


def _scope(
    sources: list[Any], entries: list[dict[str, Any]], index: int, patched: CheckModule
) -> tuple[list[CheckModule], int]:
    """The modules compiled and tested together for the patched one, and its position among them.

    Flat translation: the module alone. Project mode: its connected component in the import graph,
    so the tests of every module that uses it (and of what those use) run against the fix, in the
    real crate tree.
    """
    mod = entries[index].get("module")
    if mod is None:
        return [patched], 0
    by_name = {e["module"]["name"]: i for i, e in enumerate(entries) if e.get("module")}
    edges: dict[int, set[int]] = {i: set() for i in by_name.values()}
    for i in by_name.values():
        for dep in entries[i]["module"]["depends_on"]:
            if (j := by_name.get(dep)) is not None:
                edges[i].add(j)
                edges[j].add(i)
    seen, todo = {index}, [index]
    while todo:
        for j in edges[todo.pop()] - seen:
            seen.add(j)
            todo.append(j)
    keep = [i for i in sorted(seen) if i == index or entries[i]["rust"]]
    mods = [patched if i == index else _module_of(sources[i], entries[i]) for i in keep]
    return mods, keep.index(index)


def _module_of(src: Any, entry: dict[str, Any]) -> CheckModule:
    return ops.modules_for([src], [entry])[0]


def _function_needs_review(python: str | None, function: str) -> bool:
    """The review floor applied to the whole Python function, not only the TODO's snippet."""
    fn = next((f for f in ladder.py_functions(python) if f["name"] == function), None)
    if fn is None or python is None:
        return False
    text = "\n".join(python.splitlines()[fn["start"] - 1 : fn["end"]])
    return bool(apply_floor({"python_snippet": text}).get("needs_review"))


def _stored(store: PatchStore, todo_id: str, patch: str, meta: dict[str, Any], status: str) -> str:
    return store.save(todo_id, patch, {**meta, "status": status}).as_posix()


def _level(tested: dict[str, Any], equiv: dict[str, Any]) -> str:
    """What was established for an accepted fix, in words (stored with the patch)."""
    base = "check+tests" if tested["status"] == "pass" else "check"
    status = equiv["status"]
    if status == "passed":
        return f"{base}+equivalence"
    if status == "passed-judged":
        return f"{base}+equivalence (judged)"
    if status == "opted-out":
        return f"{base}, not equivalence"
    return f"{base} (equivalence not applicable)"


def _equivalence(
    modules: list[CheckModule],
    index: int,
    files: list[dict[str, Any]],
    function: str,
    *,
    equiv: Any,
    no_equiv: bool,
    needs_review: bool,
    acked: bool,
) -> tuple[dict[str, Any], str | None]:
    """The equivalence rung of `apply`: (equiv document, why-not-accepted).

    Equivalence is required whenever it is applicable (a pure function with a JSON-able signature).
    Running the Python needs consent (`--run-python`), so without it an applicable function is
    `unverified`; `--no-equiv` is the explicit opt-out and is recorded as such.
    """
    from python2rust.verify import equiv as eqv

    if function == ladder.MODULE:
        inapplicable = "the TODO is outside every Python function (module-level code)"
    else:
        inapplicable = eqv.static_applicability(modules[index], files[index], function)
    if inapplicable:
        return {"status": "not-applicable", "reason": inapplicable, "decision": "accepted"}, None
    if no_equiv:
        why = "--no-equiv: the fix was not compared with the Python"
        return {"status": "opted-out", "reason": why, "decision": "accepted"}, None
    if equiv is None:
        why = (
            f"equivalence applies to {function} but was not checked: pass --run-python (it executes "
            "the Python in a sandbox) to compare outputs, or --no-equiv to accept at check+tests only"
        )
        return {"status": "not-run", "reason": why, "decision": "unverified"}, why
    eq = eqv.equiv_for_function(modules, index, files, function, equiv)
    decision, why = eqv.apply_decision(eq, needs_review=needs_review, acked=acked, comparable=True)
    vouched = eqv.judged_accepted_by(
        eq, needs_review=needs_review, acked=acked, accept_judged=equiv.accept_judged
    )
    doc = {**eq, "decision": decision, "needs_review": needs_review, "judged_accepted_by": vouched}
    return doc, why if decision != "accepted" else None


def _plan_owner(root: Path, plan: dict[str, Any], file: str) -> bool:
    """Is `file` (a path as given) one of the planned modules or one of their tests?"""
    try:
        rel = Path(file).resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return False
    return rel in {f for u in plan["units"] for f in (*u["files"], *u["tests"])}


def _open_sources(
    stack: ExitStack, root: Path, todo_id: str, paths: list[str], unit: str | None
) -> tuple[list[Any], bool]:
    """(sources, scoped): what `apply` translates for the TODO.

    A fix is judged against the project graph, never against one file: with a workflow plan the
    sources are every planned module and test (`--unit`, or any `--source` that is a planned file, or
    no `--source` at all); without one, the directory `translate -o DIR` remembered, else the paths
    as given. `scoped` says the sources came from the plan (the scratch layout lives in `stack`).
    """
    from python2rust.workflow import state

    plan = state.load_plan(root)
    if unit is not None:
        if plan is None:
            raise UsageError("--unit needs a plan: run `python2rust plan` first")
        return stack.enter_context(
            scoping.open_unit(root, plan, scoping.unit_of(plan, unit))
        ).sources, True
    if plan is not None and (not paths or all(_plan_owner(root, plan, p) for p in paths)):
        scope = stack.enter_context(scoping.open_unit(root, plan, plan["units"][0]))
        return scope.sources, True
    if not paths:
        known = index_lookup(root, todo_id)
        if known is None or not Path(known).exists():
            raise UsageError(
                f"do not know which Python file holds {todo_id}: pass --source PATH, "
                "or run `python2rust translate -o DIR` first so the TODO is indexed"
            )
        paths = [known]
    # a single file that lives in a project `translate` was given is part of that project
    widened = [project_root_of(root, p) or p if Path(p).is_file() else p for p in paths]
    return inputs.collect(list(dict.fromkeys(widened))), False


FUNCTION_ID = "fn-"  # ids of the function-body fixes `port` stores (not a core TODO id)


def _function_target(
    sources: list[Any], entries: list[dict[str, Any]], fid: str, legacy_file: str | None
) -> tuple[int, dict[str, Any], dict[str, Any]] | None:
    """(source index, the function, a stand-in TODO) for a `port` function-body fix, or None.

    The stand-in carries what the pipeline reads of a TODO: the Rust function header (the
    constant-body rule reads its parameters), the Python function, and whether it needs review.
    """
    for i, (src, entry) in enumerate(zip(sources, entries, strict=True)):
        info = py_function_ids(src.text, src.display).get(fid)
        if info is None and src.display == legacy_file:
            info = py_function_ids(src.text).get(fid)
        span = (
            function_span(entry["rust"], entry["source_map"], info["start"], info["end"])
            if info and entry["rust"]
            else None
        )
        if info is None or span is None:
            continue
        start, b0, _ = span
        inside = [t for t in entry["todos"] if info["start"] <= t["line"] <= info["end"]]
        todo = {
            "id": fid, "kind": "function-body", "code": "function-body",
            "rust_context": entry["rust"][start:b0], "python_snippet": info["snippet"],
            "rust_line": entry["rust"].count("\n", 0, start) + 1,
            "needs_review": any(t["needs_review"] for t in inside),
        }  # fmt: skip
        return i, info, todo
    return None


def apply_patch(
    todo_id: str,
    patch: str | None,
    *,
    paths: list[str],
    config_path: str | None,
    project: str,
    author: str,
    deps_from: str | None = None,
    offline: bool = False,
    timeout: float = 300,
    target_dir: str | None = None,
    equiv: Any = None,
    ack_review: str | None = None,
    require_equiv: bool = False,
    no_equiv: bool = False,
    allow_constant_body: bool = False,
    unit: str | None = None,
) -> tuple[dict[str, Any], int]:
    """Gate, splice and verify one fix, then store it. Exit: 0 accepted, 1 rejected by the gate,
    refused (a TODO inside tests) or unverified, 2 unknown TODO, 4 the Rust does not compile, a
    test fails or the output differs from the Python.

    Accepted means: the patched function compiles, every translated test that lives in the module
    or reaches its functions passes (tests that reach another open TODO are listed, not run), and
    the output equals the Python's wherever that can be compared. The comparison needs `equiv` (an
    `EquivOptions`, i.e. `--run-python`); without it an applicable function is `unverified`, unless
    `no_equiv` (`--no-equiv`) opts out, which is recorded and lowers `verified_level`.
    `require_equiv` is the old spelling of the default and changes nothing.
    """
    check_id(todo_id)
    store = PatchStore(project)
    found = store.load(todo_id) if patch is None or todo_id.startswith(FUNCTION_ID) else None
    if patch is None:
        if found is None or not store.authentic(todo_id, *found):
            raise UsageError(f"no --patch given and no authenticated stored patch for {todo_id}")
        patch = found[0]
    if not patch.strip():
        raise UsageError("the patch is empty")
    if no_equiv and (equiv is not None or require_equiv):
        raise UsageError("--no-equiv contradicts --run-python and --require-equiv")
    root = Path(project)
    with ExitStack() as stack:
        sources, scoped = _open_sources(stack, root, todo_id, paths, unit)
        entries = ops.run_translate(
            sources, config_path, project=project, skip=frozenset({todo_id}),
            builtin_errors=ops.WORKFLOW_BUILTIN_ERRORS,
        )  # fmt: skip
    info: dict[str, Any] | None = None
    if todo_id.startswith(FUNCTION_ID):
        legacy_file = found[1].get("file") if found and store.authentic(todo_id, *found) else None
        target = _function_target(sources, entries, todo_id, legacy_file)
        hit = (target[0], target[2]) if target else None
        info = target[1] if target else None
    else:
        hit = next(
            ((i, t) for i, e in enumerate(entries) for t in e["todos"] if t["id"] == todo_id), None
        )
    if hit is None:
        where = f"unit {unit}" if unit else ", ".join(paths) or "the planned project"
        raise UsageError(
            f"no TODO or function with id {todo_id} in {where}: ids change when the Python snippet "
            "changes; run `python2rust todos` for the current ids"
        )
    pi, todo = hit
    src, entry = sources[pi], entries[pi]

    if testrun.is_test_file(src.display) or testrun.todo_in_tests(
        entry["rust"] or "", todo["rust_line"]
    ):
        return _doc(
            todo_id, "rejected", EXIT_FINDINGS, file=src.display,
            reason="the TODO is inside translated test code: a fix must not be applied to tests "
            "(a test is the oracle; fix the code under test, or leave the test TODO for a human)",
        )  # fmt: skip
    allow = gate_allowlist(config_path)
    violations = gate(patch, allow)
    warnings: list[dict[str, Any]] = []
    if todo["kind"] == "function-body":
        violations += constant_body_violations(
            patch,
            todo["rust_context"],
            todo["python_snippet"],
            [*allow, *(["constant-body"] if allow_constant_body else [])],
        )
        warnings = constant_body_warnings(patch, todo["rust_context"], todo["python_snippet"])
    if allow:  # never silent: a relaxed gate is part of the record
        warnings.append(
            {
                "token": "gate-relaxed",
                "line": 0,
                "message": f"anti-cheat rules disabled by [patch_gate] allow in {config_path}: {', '.join(allow)}",
            }
        )
    gate_doc = {
        "passed": not violations,
        "violations": violations,
        "allowed": allow,
        "warnings": warnings,
    }
    if violations:
        first = violations[0]
        return _doc(
            todo_id, "rejected", EXIT_FINDINGS, file=src.display, gate=gate_doc,
            reason=f"anti-cheat gate: {first['token']} at patch line {first['line']}: {first['message']}",
        )  # fmt: skip

    try:
        if info is None:
            rust, smap, todos = splice(
                entry["rust"], entry["source_map"], entry["todos"], todo, patch
            )
            marker_line = rust[: rust.index(f"python2rust:{todo_id}{{")].count("\n") + 1
            # the spliced TODO is fixed now: only other open todo!()s still stub a function or panic
            todos = [{**t, "state": "patched"} if t["id"] == todo_id else t for t in todos]
        else:  # a whole function body: every TODO inside it goes with it
            rust, smap, todos = replace_function_body(
                entry["rust"],
                entry["source_map"],
                entry["todos"],
                info["start"],
                info["end"],
                patch,
            )
            marker_line = 0
            todos = [
                {**t, "state": "patched"} if info["start"] <= t["line"] <= info["end"] else t
                for t in todos
            ]
    except SpliceError as exc:
        raise UsageError(str(exc)) from exc
    module = CheckModule(
        src.display, rust, todos, src.text, smap, entry.get("required_crates"),
        (entry.get("module") or {}).get("crate_path"), entry.get("tests") or [],
    )  # fmt: skip
    if scoped:  # the file, what it imports and the tests that import it, in the real crate tree
        keep = scoping.compile_scope(sources, entries, frozenset({src.display}))
        modules = [module if i == pi else _module_of(sources[i], entries[i]) for i in keep]
        mi = keep.index(pi)
    else:
        modules, mi = _scope(sources, entries, pi, module)
    verdict = ladder.verify_units(
        modules,
        "check",
        deps_from=deps_from,
        offline=offline,
        timeout=timeout,
        target_dir=target_dir,
    )
    fl = verdict["files"][mi]
    function = info["name"] if info else ladder.Unit(module).fn_of(marker_line) or ladder.MODULE
    fn = next((f for f in fl["functions"] if f["function"] == function), None)
    rungs = fn["rungs"] if fn else {k: v["status"] for k, v in fl["rungs"].items()}
    verification = {
        "level": "check",
        "rungs": rungs,
        "fmt_advisory": rungs.get("fmt"),
        "errors": (fn["messages"] if fn else [])[:20],
        "tools": verdict["tools"],
    }
    common = {
        "file": src.display,
        "function": function,
        "gate": gate_doc,
        "verification": verification,
    }
    if "fail" in (rungs.get("parse"), rungs.get("check")):
        return _doc(
            todo_id, "failed", EXIT_COMPILE, **common,
            reason="the patched function does not pass the ladder; nothing was stored",
        )  # fmt: skip
    meta = _meta(todo, src, author, rungs)
    if info is not None:
        meta = {**meta, "kind": "function-body", "function": function}
    if rungs.get("check") != "pass":
        why = fl["rungs"]["check"]["detail"] or "cargo is not available"
        return _doc(
            todo_id, "unverified", EXIT_FINDINGS, **common,
            patch_path=_stored(store, todo_id, patch, meta, "unverified"),
            reason=f"could not verify ({why}); stored but NOT accepted and NOT applied by translate",
        )  # fmt: skip
    cargo = {
        "deps_from": deps_from,
        "offline": offline,
        "timeout": timeout,
        "target_dir": target_dir,
    }
    tested = testrun.run_tests(modules, mi, **cargo)
    verification["test_rung"] = tested["status"]
    if tested.get("scope"):
        verification["tests"] = {
            k: tested[k] for k in ("scope", "passed", "failed", "skipped_todo", "out_of_scope")
        }
    if tested["status"] == "fail":
        return _doc(
            todo_id, "failed", EXIT_COMPILE, **common,
            reason=f"the project's tests fail with this fix ({_test_failure(tested)}); nothing was stored",
        )  # fmt: skip
    if tested["status"] == "unverified":
        return _doc(
            todo_id, "unverified", EXIT_FINDINGS, **common,
            patch_path=_stored(store, todo_id, patch, meta, "unverified"),
            reason=f"the module has tests but they could not run ({tested['detail']}); stored but NOT "
            "accepted and NOT applied by translate",
        )  # fmt: skip
    # a plan names files from the project root: the Python is loaded from an absolute path
    named = [replace(m, name=str(root.resolve() / m.name)) for m in modules] if scoped else modules
    eq_doc, why = _equivalence(
        named, mi, verdict["files"], function, equiv=equiv, no_equiv=no_equiv,
        needs_review=bool(todo["needs_review"]) or _function_needs_review(src.text, function),
        acked=ack_review == todo_id,
    )  # fmt: skip
    common["equiv"] = eq_doc
    if eq_doc["decision"] == "failed":
        return _doc(todo_id, "failed", EXIT_COMPILE, **common, reason=why)
    if eq_doc["decision"] == "unverified":
        return _doc(
            todo_id, "unverified", EXIT_FINDINGS, **common,
            patch_path=_stored(store, todo_id, patch, meta, "unverified"),
            reason=f"{why}; stored but NOT accepted and NOT applied by translate",
        )  # fmt: skip
    level = _level(tested, eq_doc)
    meta = {**meta, "verified_level": level, "equiv": eq_doc["status"]}
    return _doc(
        todo_id, "accepted", EXIT_OK, **common, verified_level=level,
        patch_path=_stored(store, todo_id, patch, meta, "accepted"),
    )  # fmt: skip
