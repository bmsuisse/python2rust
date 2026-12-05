"""The verification ladder behind `verify`, `coverage` and `apply`.

Rungs, in order: parse (rustfmt can read it), fmt (rustfmt would not change it), check
(`cargo check`), clippy (`cargo clippy`, no warnings), test (`cargo test`). Every Python function
gets a verdict: the result of each rung and the highest rung reached before the first failure.

`functions_check_clean` is the honest headline: functions that have Rust output, contain no
`todo!()`, and pass `cargo check`. Merely having no TODO proves nothing (the Rust may not compile),
and a function whose `todo!()` compiles has not been translated.
"""

from __future__ import annotations

import ast
import difflib
import re
import shutil
import subprocess
from collections import Counter
from collections.abc import Sequence
from typing import Any

from python2rust.verify import check as chk
from python2rust.verify.check import CheckModule

LEVELS = ("parse", "fmt", "check", "clippy", "test", "equiv")
MODULE = "<module>"  # pseudo-function for errors outside any Python function
_STUB_CALL = re.compile(r"\b(?:todo|unimplemented)!\s*\(")
_RUSTFMT_LOC = re.compile(r"-->\s*\S+:(\d+):\d+")
_TEST_LINE = re.compile(r"^test (\S+) \.\.\. (ok|FAILED|ignored)", re.M)


def py_functions(source: str | None) -> list[dict[str, Any]]:
    """Top-level functions and class methods as `{name, start, end}` (qualified `Class.method`)."""
    if not source:
        return []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    out: list[dict[str, Any]] = []

    def add(node: ast.FunctionDef | ast.AsyncFunctionDef, prefix: str) -> None:
        out.append(
            {
                "name": prefix + node.name,
                "start": node.lineno,
                "end": node.end_lineno or node.lineno,
            }
        )

    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            add(node, "")
        elif isinstance(node, ast.ClassDef):
            for sub in node.body:
                if isinstance(sub, ast.FunctionDef | ast.AsyncFunctionDef):
                    add(sub, f"{node.name}.")
    return out


class Unit:
    """One Rust module plus everything needed to attribute a Rust line to a Python function."""

    def __init__(self, module: CheckModule):
        self.module = module
        self.funcs = py_functions(module.python)
        self.defs = chk._python_defs(module.python)
        self.lines = module.rust.splitlines()
        self.by_name = {f["name"] for f in self.funcs}

    def fn_of(self, rust_line: int) -> str | None:
        loc = chk.locate(self.module, rust_line, self.defs)
        pl = loc["python_line"]
        if pl is not None:
            inner = [f for f in self.funcs if f["start"] <= pl <= f["end"]]
            if inner:
                return max(inner, key=lambda f: f["start"])["name"]
        item = loc["item"]
        if (
            item and not self.funcs
        ):  # no Python source (a .rs input): the source map's item names it
            return item
        return None

    def present(self) -> set[str]:
        return {
            fn for n, line in enumerate(self.lines, 1) if line.strip() and (fn := self.fn_of(n))
        }

    def stubbed(self) -> set[str]:
        """Functions whose Rust still contains todo!() / unimplemented!() (or an open core todo)."""
        clean = _strip(self.module.rust).splitlines()
        hits = {
            fn
            for n, line in enumerate(clean, 1)
            if _STUB_CALL.search(line) and (fn := self.fn_of(n))
        }
        for t in self.module.todos:
            if t.get("state") != "patched" and (fn := self.fn_of(t["rust_line"])):
                hits.add(fn)
        return hits


def _strip(rust: str) -> str:
    from python2rust.agent.patches import strip_noise

    return strip_noise(rust)  # code only: strings and comments blanked


# --- rustfmt rungs ------------------------------------------------------------------------------


def rustfmt_run(rust: str) -> dict[str, Any]:
    exe = shutil.which("rustfmt")
    if exe is None:
        return {"available": False, "ok": False, "formatted": None, "error_lines": []}
    try:
        p = subprocess.run(
            [exe, "--edition", "2024", "--emit", "stdout"],
            input=rust, capture_output=True, text=True, timeout=60,
        )  # fmt: skip
    except subprocess.TimeoutExpired:  # present but unusable: reported as such, not as "missing"
        return {
            "available": True,
            "ok": False,
            "formatted": None,
            "error_lines": [],
            "error": "rustfmt timed out after 60s",
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "available": True,
            "ok": False,
            "formatted": None,
            "error_lines": [],
            "error": f"rustfmt could not be run: {exc}",
        }
    lines = [int(m.group(1)) for m in _RUSTFMT_LOC.finditer(p.stderr)]
    return {"available": True, "ok": p.returncode == 0, "formatted": p.stdout, "error_lines": lines}


def _changed_lines(original: str, formatted: str) -> list[int]:
    a, b = original.splitlines(), formatted.splitlines()
    out: list[int] = []
    for tag, i1, i2, _, _ in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag != "equal":
            out += list(range(i1 + 1, max(i2, i1 + 1) + 1))
    return out


# --- the ladder ---------------------------------------------------------------------------------


def _rung(status: str, **extra: Any) -> dict[str, Any]:
    return {"status": status, "errors": 0, "detail": None, **extra}


def _clippy_available() -> bool:
    try:
        return chk.clippy_version() is not None
    except chk.ToolError:
        return True  # installed but failing: the clippy rung itself will report why


def verify_units(
    modules: list[CheckModule],
    level: str = "check",
    *,
    deps_from: str | None = None,
    offline: bool = False,
    timeout: float = 300,
    target_dir: str | None = None,
    equiv: Any = None,
    only: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Run the ladder up to `level` over `modules` (or just the rungs named in `only`); returns the `files` part of the verify document.

    `equiv` (an `equiv.EquivOptions`) is what lets the `equiv` rung execute the module's Python;
    without it that rung is reported `unverified` and nothing runs.
    """
    wanted = tuple(only) if only else LEVELS[: LEVELS.index(level) + 1]
    units = [Unit(m) for m in modules]
    # per module: {rung: {"result": rung-dict, "fails": {function-or-MODULE: [messages]}}}
    results: list[dict[str, dict[str, Any]]] = [{} for _ in units]
    tools = {
        "rustfmt": shutil.which("rustfmt") is not None,
        "cargo": shutil.which("cargo") is not None,
        "clippy": _clippy_available() if "clippy" in wanted else None,
    }

    def record(
        i: int,
        rung: str,
        status: str,
        fails: dict[str, list[str]],
        detail: str | None = None,
        **x: Any,
    ):
        results[i][rung] = {
            "result": _rung(status, errors=sum(map(len, fails.values())), detail=detail, **x),
            "fails": fails,
        }

    if "parse" in wanted or "fmt" in wanted:
        for i, u in enumerate(units):
            fmt = rustfmt_run(u.module.rust)
            if not fmt["available"] or fmt.get("error"):
                why = fmt.get("error") or "rustfmt not found on PATH"
                for rung in ("parse", "fmt"):
                    if rung in wanted:
                        record(i, rung, "unverified", {}, why)
                continue
            parse_fails: dict[str, list[str]] = {}
            if not fmt["ok"]:
                for line in fmt["error_lines"] or [0]:
                    parse_fails.setdefault(u.fn_of(line) or MODULE if line else MODULE, []).append(
                        f"line {line}"
                    )
            record(i, "parse", "pass" if fmt["ok"] else "fail", parse_fails)
            if "fmt" in wanted:
                if not fmt["ok"]:
                    record(i, "fmt", "skipped", {}, "does not parse")
                else:
                    fails: dict[str, list[str]] = {}
                    for line in _changed_lines(u.module.rust, fmt["formatted"]):
                        fails.setdefault(u.fn_of(line) or MODULE, []).append(f"line {line}")
                    record(i, "fmt", "fail" if fails else "pass", fails)

    def cargo_rung(sub: str, rung: str, levels: tuple[str, ...]) -> None:
        run = chk.run_cargo(
            modules,
            sub,
            deps_from=deps_from,
            offline=offline,
            timeout=timeout,
            target_dir=target_dir,
        )
        if run.status != "ran":
            for i in range(len(units)):
                record(i, rung, "unverified", {}, run.reason)
            return
        diags = chk.diagnostics_from(run.messages, modules, run.names, levels=levels)
        failure = chk.cargo_failure(run, diags)
        if sub == "test" and _TEST_LINE.search(run.text):
            failure = None  # cargo exits non-zero when a test fails; the per-test lines say which
        if failure and not diags:
            for i in range(len(units)):
                record(i, rung, "unverified", {}, failure)
            return
        by_file = {f"src/{n}.rs": i for i, n in enumerate(run.names)}
        fails: list[dict[str, list[str]]] = [{} for _ in units]
        for d in diags:
            i = by_file.get(d["rust_file"] or "")
            if i is None:
                continue
            fn = units[i].fn_of(d["rust_line"]) if d["rust_line"] else None
            fails[i].setdefault(fn or MODULE, []).append(
                f"{d['code'] or d['category']}: {d['message']}"
            )
        unmapped = [d for d in diags if (d["rust_file"] or "") not in by_file]
        for i in range(len(units)):
            extra = {"diagnostics": [d for d in diags if by_file.get(d["rust_file"] or "") == i]}
            if unmapped and i == 0:
                fails[0].setdefault(MODULE, []).extend(d["message"] for d in unmapped)
            record(i, rung, "fail" if fails[i] else "pass", fails[i], None, **extra)
        if rung == "test":
            _record_tests(run, units, results, record)

    if "check" in wanted:
        cargo_rung("check", "check", ("error",))
    if "clippy" in wanted:
        cargo_rung("clippy", "clippy", ("error", "warning"))
    if "test" in wanted:
        cargo_rung("test", "test", ("error",))

    files = []
    for u, res in zip(units, results, strict=True):
        files.append(_file_verdict(u, res, wanted))
    doc: dict[str, Any] = {"level": level, "tools": tools, "files": files}
    if "equiv" in wanted and equiv is not None:
        from python2rust.verify import equiv as eq

        doc.update(eq.run_equiv(units, files, equiv))
    return doc


def _record_tests(
    run: chk.CargoRun, units: list[Unit], results: list[dict[str, Any]], record: Any
) -> None:
    tests = _TEST_LINE.findall(run.text)
    ran = [t for t in tests if t[1] != "ignored"]
    if not ran:
        for i in range(len(units)):
            if results[i]["test"]["result"]["status"] == "pass":
                record(i, "test", "skipped", {}, "no tests in the generated Rust")
        return
    for path, outcome in ran:
        if outcome != "FAILED":
            continue
        mod = path.split("::")[0]
        i = run.names.index(mod) if mod in run.names else 0
        leaf = path.split("::")[-1]
        fn = next(
            (
                n
                for n in sorted(units[i].by_name, key=len, reverse=True)
                if n.split(".")[-1] in leaf
            ),
            MODULE,
        )
        res = results[i]["test"]
        res["fails"].setdefault(fn, []).append(f"test failed: {path}")
        res["result"].update(status="fail", errors=sum(map(len, res["fails"].values())))
    for i in range(len(units)):
        res = results[i]["test"]
        res["result"]["detail"] = (
            f"{sum(1 for t in ran if t[1] == 'ok')} passed, {sum(1 for t in ran if t[1] == 'FAILED')} failed"
        )


def _file_verdict(
    u: Unit, res: dict[str, dict[str, Any]], wanted: tuple[str, ...]
) -> dict[str, Any]:
    present, stubbed = u.present(), u.stubbed()
    names = [f["name"] for f in u.funcs] or sorted(present)
    starts = {f["name"]: f["start"] for f in u.funcs}
    functions = []
    for name in names + ([MODULE] if any(MODULE in r["fails"] for r in res.values()) else []):
        rungs = {}
        for rung in wanted:
            r = res.get(rung)
            if r is None:
                rungs[rung] = "unverified"
            elif name in r["fails"]:
                rungs[rung] = "fail"
            else:
                rungs[rung] = r["result"]["status"] if r["result"]["status"] != "fail" else "pass"
        highest = None
        for rung in wanted:
            if rungs[rung] != "pass":
                break
            highest = rung
        has_item = name in present
        has_todo = name in stubbed
        check_status = rungs.get("check")
        functions.append(
            {
                "function": name,
                "kind": "module" if name == MODULE else "function",
                "py_line": starts.get(name),
                "has_item": has_item,
                "has_todo": has_todo,
                "rungs": rungs,
                "highest_rung": highest,
                "check_clean": name != MODULE
                and has_item
                and not has_todo
                and check_status == "pass",
                "messages": sorted({m for r in res.values() for m in r["fails"].get(name, [])})[
                    :20
                ],
            }
        )
    return {
        "file": u.module.name,
        "rungs": {r: res[r]["result"] if r in res else _rung("unverified") for r in wanted},
        "functions": functions,
    }


def verify_summary(files: list[dict[str, Any]], wanted_level: str) -> dict[str, Any]:
    funcs = [f for fl in files for f in fl["functions"] if f["kind"] == "function"]
    checks = Counter(f["rungs"].get("check") for f in funcs)
    # numbers are only claimed when every function was actually compiled (cargo present and working)
    has_check = LEVELS.index(wanted_level) >= LEVELS.index("check") and checks["unverified"] == 0
    reached_check = LEVELS.index(wanted_level) >= LEVELS.index("check")
    out: dict[str, Any] = {
        "files": len(files),
        "functions_total": len(funcs),
        "functions_with_rust": sum(f["has_item"] for f in funcs),
        "functions_translated": sum(f["has_item"] and not f["has_todo"] for f in funcs),
        "functions_check_pass": checks["pass"] if has_check else None,
        "functions_check_clean": sum(f["check_clean"] for f in funcs) if has_check else None,
        "functions_unverified": checks["unverified"] if reached_check else None,
        "failing_functions": sum(
            1 for fl in files for f in fl["functions"] if "fail" in f["rungs"].values()
        ),
        "highest_rung_counts": dict(Counter(f["highest_rung"] or "none" for f in funcs)),
    }
    clean = sum(f["check_clean"] for f in funcs)
    out["functions_check_clean_pct"] = (
        round(100.0 * clean / len(funcs), 1) if has_check and funcs else None
    )
    if wanted_level == "equiv":
        from python2rust.verify.equiv import summary_fields

        out.update(summary_fields(files))
    return out
