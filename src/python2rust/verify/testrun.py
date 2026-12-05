"""The `test` rung of `apply`: which translated tests may run while other TODOs are still open.

A module with two TODOs would make every single fix fail if all its tests ran: the second
`todo!()` panics inside whatever test reaches it. So each test is classified before the run, from
the Rust text alone (conservative: names, not types):

* **runs** and must pass: it reaches no open TODO;
* **skipped-todo**: it contains an open `todo!()` or mentions a function that (transitively) does.
  It is listed in the verification document, counted neither as passed nor as failed;
* **out of scope**: it neither lives in the patched module nor reaches one of its functions.

A test that panics with a `todo!()` message anyway (the static reach missed it) is `skipped-todo`
too, never `failed`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from python2rust.agent.patches import strip_noise
from python2rust.verify import check as chk
from python2rust.verify.check import CheckModule

_TOKEN = re.compile(r"\bmod\s+(?:r#)?(\w+)\s*\{|\bfn\s+(?:r#)?(\w+)|[{}()\[\];]")
_IDENT = re.compile(r"(?:r#)?([A-Za-z_]\w*)")
_STUB = re.compile(r"\b(?:todo|unimplemented)\s*!")
_TEST_ATTR = re.compile(r"#\s*\[\s*test\s*\](?:\s*#\s*\[[^\]]*\])*\s*(?:pub\s+)?(?:async\s+)?$")
_CFG_TEST = re.compile(r"#\s*\[\s*cfg\s*\(\s*test\s*\)\s*\](?:\s*#\s*\[[^\]]*\])*\s*(?:pub\s+)?$")
_TODO_PANIC = re.compile(r"python2rust [0-9A-Za-z]+ PY2RS\d+")
_BLOCK = re.compile(r"^---- (\S+) stdout ----\n(.*?)(?=^---- |^failures:|\Z)", re.M | re.S)


@dataclass
class RustFn:
    name: str
    mods: tuple[str, ...]
    start_line: int
    end_line: int
    idents: frozenset[str]
    stub: bool  # contains todo!() / unimplemented!() or an open core TODO
    is_test: bool  # a #[test] function
    in_test_mod: bool  # inside `#[cfg(test)] mod ...` or a module named `tests`

    @property
    def path(self) -> str:
        return "::".join([*self.mods, self.name])


@dataclass
class Scan:
    fns: list[RustFn] = field(default_factory=list)
    test_spans: list[tuple[int, int]] = field(default_factory=list)  # lines of test modules/fns


def scan_rust(rust: str, open_todo_lines: Iterable[int] = ()) -> Scan:
    """Functions of `rust` with their module path, identifiers and test/stub flags."""
    clean = strip_noise(rust)
    todo_lines = sorted(open_todo_lines)
    out = Scan()
    # frames: ("mod", name, is_test_mod, start_off) | ("fn", name, body_start, fn_start) | ("other",)
    stack: list[tuple[Any, ...]] = []
    pending: tuple[str, int] | None = None
    pdepth = 0

    def line_of(off: int) -> int:
        return clean.count("\n", 0, off) + 1

    for m in _TOKEN.finditer(clean):
        tok = m.group()
        if m.group(1) is not None:  # `mod name {`
            before = clean[max(0, m.start() - 200) : m.start()]
            before = re.sub(r"(?:pub(?:\([^)]*\))?\s+)$", "", before)
            test_mod = bool(_CFG_TEST.search(before)) or m.group(1) == "tests"
            stack.append(("mod", m.group(1), test_mod, m.start()))
        elif m.group(2) is not None:  # `fn name`
            pending, pdepth = (m.group(2), m.start()), 0
        elif tok in "([":
            pdepth += pending is not None
        elif tok in ")]":
            pdepth -= pending is not None
        elif tok == ";":
            if pending is not None and pdepth <= 0:
                pending = None
        elif tok == "{":
            if pending is not None and pdepth <= 0:
                stack.append(("fn", pending[0], m.end(), pending[1]))
                pending = None
            else:
                stack.append(("other",))
        elif tok == "}" and stack:
            frame = stack.pop()
            if frame[0] == "mod" and frame[2]:
                out.test_spans.append((line_of(frame[3]), line_of(m.start())))
            elif frame[0] == "fn":
                body = clean[frame[2] : m.start()]
                start, end = line_of(frame[3]), line_of(m.start())
                prefix = clean[max(0, frame[3] - 200) : frame[3]]
                prefix = re.sub(r"(?:pub(?:\([^)]*\))?\s+)$", "", prefix)
                is_test = bool(_TEST_ATTR.search(prefix))
                in_test = any(f[0] == "mod" and f[2] for f in stack)
                if is_test:
                    out.test_spans.append((start, end))
                out.fns.append(
                    RustFn(
                        frame[1],
                        tuple(f[1] for f in stack if f[0] == "mod"),
                        start,
                        end,
                        frozenset(i.group(1) for i in _IDENT.finditer(body)),
                        bool(_STUB.search(body)) or any(start <= n <= end for n in todo_lines),
                        is_test,
                        in_test,
                    )
                )
    return out


def todo_in_tests(rust: str, rust_line: int) -> bool:
    """The TODO's line is inside translated test code (a `#[test]` or a test module)."""
    return any(a <= rust_line <= b for a, b in scan_rust(rust).test_spans)


def is_test_file(display: str) -> bool:
    """A Python file that only holds tests (pytest/unittest naming)."""
    name = display.replace("\\", "/").rsplit("/", 1)[-1]
    return (
        name == "conftest.py"
        or (name.startswith("test_") and name.endswith(".py"))
        or (name.endswith("_test.py"))
    )


def _tainted(fns: list[RustFn]) -> set[str]:
    """Names of functions that still contain an open TODO, directly or through what they call."""
    tainted = {f.name for f in fns if f.stub}
    grew = True
    while grew:
        grew = False
        for f in fns:
            if f.name not in tainted and f.idents & tainted:
                tainted.add(f.name)
                grew = True
    return tainted


def _reaching(fns: list[RustFn], seeds: set[str]) -> set[str]:
    """Names of functions that (transitively, by name) use one of `seeds`, seeds included."""
    names = set(seeds)
    grew = True
    while grew:
        grew = False
        for f in fns:
            if f.name not in names and f.idents & names:
                names.add(f.name)
                grew = True
    return names


def _norm(path: str) -> str:
    return path.replace("r#", "")


def _message(block: str) -> str:
    lines = [ln.strip() for ln in block.splitlines() if ln.strip() and "RUST_BACKTRACE" not in ln]
    return " | ".join(lines[:3])[:300]


def run_tests(
    modules: list[CheckModule],
    patched: int,
    *,
    deps_from: str | None = None,
    offline: bool = False,
    timeout: float = 300,
    target_dir: str | None = None,
) -> dict[str, Any]:
    """Run the tests that must hold for the patched module `modules[patched]`.

    Returns `{status, detail, passed, failed, skipped_todo, out_of_scope, scope}` where status is
    `pass` (at least one test ran and none failed), `fail`, `unverified` (the run did not happen or
    the tests do not compile) or `none` (nothing was left to run). Tests are reported by Rust path
    and, when the translation knows it, by Python test id.
    """
    scans = [
        scan_rust(m.rust, (t["rust_line"] for t in m.todos if t.get("state") != "patched"))
        for m in modules
    ]
    every = [f for s in scans for f in s.fns]
    tainted = _tainted(every)
    own = {f.name for f in scans[patched].fns if not f.is_test and not f.in_test_mod}
    uses_patched = _reaching([f for f in every if not f.is_test], own)
    names = [chk.crate_module_name(modules, i) for i in range(len(modules))]
    planned: list[dict[str, Any]] = []
    for i, (m, scan) in enumerate(zip(modules, scans, strict=True)):
        known = {e["rust_name"]: e for e in m.tests}
        for f in scan.fns:
            if not f.is_test:
                continue
            full = f"{names[i]}::{f.path}"
            entry: dict[str, Any] = {
                "test": full,
                "py_id": (known.get(f.path) or {}).get("py_id"),
                "file": m.name,
            }
            if f.stub or f.idents & tainted:
                via = sorted(f.idents & tainted)[:3]
                entry["why"] = (
                    "contains an open TODO"
                    if f.stub
                    else f"reaches an open TODO ({', '.join(via)})"
                )
                entry["state"] = "skipped-todo"
            elif i != patched and not f.idents & uses_patched:
                entry["state"] = "out-of-scope"
            else:
                entry["state"] = "run"
            planned.append(entry)
    doc: dict[str, Any] = {
        "status": "none",
        "detail": None,
        "scope": [m.name for m in modules],
        "passed": [],
        "failed": [],
        "skipped_todo": [
            {k: v for k, v in p.items() if k != "state"}
            for p in planned
            if p["state"] == "skipped-todo"
        ],
        "out_of_scope": sum(p["state"] == "out-of-scope" for p in planned),
    }
    if not planned:
        doc["detail"] = "no #[test] functions in the generated Rust"
        return doc
    skip = [p["test"] for p in planned if p["state"] != "run"]
    args = ["--exact"] if skip else []
    for name in skip:
        args += ["--skip", name]
    run = chk.run_cargo(
        modules, "test", deps_from=deps_from, offline=offline, timeout=timeout,
        target_dir=target_dir, test_args=args,
    )  # fmt: skip
    if run.status != "ran":
        doc.update(status="unverified", detail=run.reason)
        return doc
    diags = chk.diagnostics_from(run.messages, modules, run.names)
    if diags:
        first = diags[0]
        where = f"{first['rust_file']}:{first['rust_line']}"
        doc.update(
            status="unverified",
            detail=f"the tests do not compile ({first['code'] or first['category']}: "
            f"{first['message']} at {where})",
        )
        return doc
    if failure := chk.cargo_failure(run, diags):
        doc.update(status="unverified", detail=failure)
        return doc
    by_name = {_norm(p["test"]): p for p in planned}
    blocks = {_norm(n): b for n, b in _BLOCK.findall(run.text)}
    for path, outcome in chk.TEST_LINE.findall(run.text):
        if outcome == "ignored":
            continue
        base = by_name.get(_norm(path), {"test": path, "py_id": None, "file": None})
        item = {k: base[k] for k in ("test", "py_id", "file")}
        block = blocks.get(_norm(path), "")
        if outcome == "ok":
            doc["passed"].append(item)
        elif _TODO_PANIC.search(block):
            doc["skipped_todo"].append({**item, "why": "panicked at an open todo!()"})
        else:
            doc["failed"].append({**item, "message": _message(block)})
    p, f, s = len(doc["passed"]), len(doc["failed"]), len(doc["skipped_todo"])
    doc["detail"] = f"{p} passed, {f} failed, {s} skipped (reach an open TODO)" + (
        f", {doc['out_of_scope']} out of scope" if doc["out_of_scope"] else ""
    )
    doc["status"] = "fail" if f else ("pass" if p else "none")
    return doc
