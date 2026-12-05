"""`apply`: store an agent's fix for one TODO, behind the anti-cheat gate and the ladder."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from python2rust.agent.patches import (
    PatchStore,
    SpliceError,
    check_id,
    constant_body_warnings,
    gate,
    gate_allowlist,
    index_lookup,
    sha,
    splice,
    strip_noise,
)
from python2rust.cli import inputs, ops
from python2rust.errors import EXIT_COMPILE, EXIT_FINDINGS, EXIT_OK, UsageError
from python2rust.verify import ladder
from python2rust.verify.check import CheckModule


def _doc(todo_id: str, status: str, code: int, **fields: Any) -> tuple[dict[str, Any], int]:
    base: dict[str, Any] = {
        "file": None,
        "function": None,
        "gate": {"passed": None, "violations": [], "allowed": [], "warnings": []},
        "verification": None,
        "patch_path": None,
        "reason": None,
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


_TEST_ATTR = re.compile(r"#\s*\[\s*test\s*\]")


def _run_tests(module: CheckModule, rungs: dict[str, Any], **cargo: Any) -> dict[str, Any]:
    """The `test` rung for the patched module, when its Rust contains `#[test]` functions.

    Translated tests are the project's oracle: a fix that breaks one is rejected, and a fix whose
    tests cannot be run is `unverified`, never accepted. A module without tests reports "none".
    """
    if rungs.get("check") != "pass" or not _TEST_ATTR.search(strip_noise(module.rust)):
        return {"status": "none", "detail": None}
    verdict = ladder.verify_units([module], "test", only=("test",), **cargo)
    rung = verdict["files"][0]["rungs"]["test"]
    detail = rung["detail"]
    if rung["status"] == "fail":
        failing = [
            m
            for fn in verdict["files"][0]["functions"]
            for m in fn["messages"]
            if "test failed" in m
        ]
        detail = "; ".join(failing[:3]) or detail
    return {"status": rung["status"] if rung["status"] != "skipped" else "none", "detail": detail}


def apply_patch(
    todo_id: str,
    patch: str,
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
) -> tuple[dict[str, Any], int]:
    """Gate, splice, verify (parse, fmt, check) and store one fix. Exit: 0 accepted, 1 rejected by
    the gate or unverified, 2 unknown TODO, 4 the Rust does not compile.

    With `equiv` (an `EquivOptions`, i.e. `--run-python`) the patched function must also give the
    Python's output (see `equiv.apply_decision`); without it only `check` runs and the document
    says `equiv: not-run`.
    """
    check_id(todo_id)
    if not patch.strip():
        raise UsageError("the patch is empty")
    root = Path(project)
    if not paths:
        known = index_lookup(root, todo_id)
        if known is None or not Path(known).exists():
            raise UsageError(
                f"do not know which Python file holds {todo_id}: pass --source PATH, "
                "or run `python2rust translate -o DIR` first so the TODO is indexed"
            )
        paths = [known]
    sources = inputs.collect(paths)
    entries = ops.run_translate(sources, config_path, project=project, skip=frozenset({todo_id}))
    hit = next(
        (
            (s, e, t)
            for s, e in zip(sources, entries, strict=True)
            for t in e["todos"]
            if t["id"] == todo_id
        ),
        None,
    )
    if hit is None:
        raise UsageError(
            f"no TODO with id {todo_id} in {', '.join(paths)}: ids change when the Python snippet "
            "changes; run `python2rust todos` for the current ids"
        )
    src, entry, todo = hit

    allow = gate_allowlist(config_path)
    violations = gate(patch, allow)
    warnings = (
        constant_body_warnings(patch, todo["rust_context"], todo["python_snippet"])
        if todo["kind"] == "function-body"
        else []
    )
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
        rust, smap, todos = splice(entry["rust"], entry["source_map"], entry["todos"], todo, patch)
    except SpliceError as exc:
        raise UsageError(str(exc)) from exc
    marker_line = rust[: rust.index(f"python2rust:{todo_id}{{")].count("\n") + 1
    module = CheckModule(src.display, rust, todos, src.text, smap)
    verdict = ladder.verify_units(
        [module],
        "check",
        deps_from=deps_from,
        offline=offline,
        timeout=timeout,
        target_dir=target_dir,
    )
    fl = verdict["files"][0]
    function = ladder.Unit(module).fn_of(marker_line) or ladder.MODULE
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
    tested = _run_tests(
        module, rungs, deps_from=deps_from, offline=offline, timeout=timeout, target_dir=target_dir
    )
    common["verification"]["test_rung"] = tested["status"]
    if tested["status"] == "fail":
        return _doc(
            todo_id, "failed", EXIT_COMPILE, **common,
            reason=f"the module's tests fail with this fix ({tested['detail']}); nothing was stored",
        )  # fmt: skip
    if tested["status"] == "unverified":
        path = PatchStore(root).save(
            todo_id, patch, {**_meta(todo, src, author, rungs), "status": "unverified"}
        )
        return _doc(
            todo_id, "unverified", EXIT_FINDINGS, **common, patch_path=path.as_posix(),
            reason=f"the module has tests but they could not run ({tested['detail']}); stored but NOT "
            "accepted and NOT applied by translate",
        )  # fmt: skip
    if require_equiv and equiv is None and function != ladder.MODULE:
        path = PatchStore(root).save(
            todo_id, patch, {**_meta(todo, src, author, rungs), "status": "unverified"}
        )
        return _doc(
            todo_id, "unverified", EXIT_FINDINGS, **common, patch_path=path.as_posix(),
            reason="equivalence is required (--require-equiv) but --run-python was not given; stored but "
            "NOT accepted and NOT applied by translate",
        )  # fmt: skip
    equiv_meta = None
    if equiv is not None and rungs.get("check") == "pass" and function != ladder.MODULE:
        from python2rust.verify import equiv as eqv

        # the spliced TODO is fixed now: only other todo!() calls would still block the comparison
        patched = [{**t, "state": "patched"} if t["id"] == todo_id else t for t in todos]
        eq_module = CheckModule(src.display, rust, patched, src.text, smap)
        if fn is not None:
            fn["has_todo"] = function in ladder.Unit(eq_module).stubbed()
        eq = eqv.equiv_for_function(eq_module, fl, function, equiv)
        decision, why = eqv.apply_decision(
            eq, needs_review=bool(todo["needs_review"]), acked=ack_review == todo_id
        )
        common["equiv"] = {**eq, "decision": decision}
        equiv_meta = eq["status"]
        if decision == "failed":
            return _doc(todo_id, "failed", EXIT_COMPILE, **common, reason=why)
        if decision == "unverified":
            path = PatchStore(root).save(
                todo_id, patch, {**_meta(todo, src, author, rungs), "status": "unverified"}
            )
            return _doc(
                todo_id, "unverified", EXIT_FINDINGS, **common, patch_path=path.as_posix(),
                reason=f"{why}; stored but NOT accepted and NOT applied by translate",
            )  # fmt: skip
    meta = {
        **_meta(todo, src, author, rungs),
        **({"equiv": equiv_meta} if equiv_meta else {}),
    }
    store = PatchStore(root)
    if rungs.get("check") != "pass":
        why = fl["rungs"]["check"]["detail"] or "cargo is not available"
        path = store.save(todo_id, patch, {**meta, "status": "unverified"})
        return _doc(
            todo_id, "unverified", EXIT_FINDINGS, **common, patch_path=path.as_posix(),
            reason=f"could not verify ({why}); stored but NOT accepted and NOT applied by translate",
        )  # fmt: skip
    path = store.save(todo_id, patch, {**meta, "status": "accepted"})
    return _doc(todo_id, "accepted", EXIT_OK, **common, patch_path=path.as_posix())
