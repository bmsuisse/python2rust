"""`eval`: translate and verify a corpus, and report numbers that can go in a README.

A corpus is a directory of `.py` files, optionally with an `expected.json` such as
`{"min": {"functions_check_clean_pct": 60}, "max": {"todos_per_100_lines": 4}}` over the metric
names below. `--baseline FILE` compares with an earlier `eval --json` document; `--baseline py2many`
runs py2many on the same files and counts the ones with usable output (it parses with rustfmt).
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from python2rust.cli import inputs, ops
from python2rust.errors import EXIT_FINDINGS, EXIT_INTERNAL, EXIT_OK, UsageError
from python2rust.verify import ladder

# metric -> True when a higher value is better (used for baseline regressions)
DIRECTION = {
    "functions_check_clean_pct": True,
    "functions_translated": True,
    "files_fully_clean": True,
    "todos_per_100_lines": False,
}


def code_lines(text: str | None) -> int:
    return sum(
        1 for ln in (text or "").splitlines() if ln.strip() and not ln.strip().startswith("#")
    )


def load_expected(corpus: Path) -> dict[str, dict[str, float]]:
    path = corpus / "expected.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise UsageError(f"{path} is not valid JSON: {exc}") from exc
    return {k: v for k, v in data.items() if k in ("min", "max") and isinstance(v, dict)}


def _per_100(count: int, lines: int) -> float:
    return round(100.0 * count / lines, 2) if lines else 0.0


def metrics(
    sources: list[inputs.Source], entries: list[dict[str, Any]], ladder_doc: dict[str, Any]
) -> dict[str, Any]:
    summary = ladder.verify_summary(ladder_doc["files"], ladder_doc["level"])
    by_file = {f["file"]: f for f in ladder_doc["files"]}
    lines = sum(code_lines(s.text) for s in sources)
    open_todos = [t for e in entries for t in e["todos"] if t["state"] == "open"]
    verified = summary["functions_check_clean"] is not None

    def fully_clean(e: dict[str, Any]) -> bool:
        fl = by_file.get(e["file"])
        if e["status"] != "clean" or fl is None:
            return False
        return (
            verified
            and fl["rungs"]["check"]["status"] == "pass"
            and all(f["check_clean"] for f in fl["functions"] if f["kind"] == "function")
        )

    parses = sum(
        1 for fl in ladder_doc["files"] if fl["rungs"].get("parse", {}).get("status") == "pass"
    )
    return {
        "files": len(entries),
        "python_lines": lines,
        "functions_total": summary["functions_total"],
        "functions_translated": summary["functions_translated"],
        "functions_check_clean": summary["functions_check_clean"],
        "functions_check_clean_pct": summary["functions_check_clean_pct"],
        "functions_unverified": summary["functions_unverified"],
        "files_fully_clean": sum(fully_clean(e) for e in entries) if verified else None,
        "files_with_parsing_rust": parses,
        "todos_open": len(open_todos),
        "todos_per_100_lines": _per_100(len(open_todos), lines),
        "todos_per_100_lines_by_code": {
            k: _per_100(v, lines) for k, v in sorted(Counter(t["code"] for t in open_todos).items())
        },
        "todos_per_100_lines_by_kind": {
            k: _per_100(v, lines) for k, v in sorted(Counter(t["kind"] for t in open_todos).items())
        },
        "needs_review": sum(t["needs_review"] for e in entries for t in e["todos"]),
        "drift_count": ops.summarize(entries)["drift_count"],
        "drift_by_code": ops.summarize(entries)["drift_by_code"],
    }


# --- baselines ----------------------------------------------------------------------------------


PY2MANY_TESTED = "0.9"
PY2MANY_WARNING = (
    "py2many EXECUTES code derived from its input while transpiling (it evals input-derived text), "
    "so --run-py2many may only be used on corpora you trust; python2rust itself never does this"
)


def py2many_command(explicit: str | None = None) -> list[str] | None:
    """py2many from --py2many-cmd, else `py2many` on PATH. Never fetched implicitly (no uvx)."""
    if explicit:
        return shlex.split(explicit)
    if exe := shutil.which("py2many"):
        return [exe]
    return None


def _scrubbed_env() -> dict[str, str]:
    keep = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "PYTHONUTF8")
    return {k: v for k, v in os.environ.items() if k in keep}


def run_py2many(
    sources: list[inputs.Source], timeout: float = 60, command: str | None = None
) -> dict[str, Any]:
    """Run py2many (--rust) on each file; a file is usable if it exits 0 and rustfmt parses the output.

    Opt-in only (see PY2MANY_WARNING): each file runs in its own subprocess with a timeout, a scratch
    working directory and a scrubbed environment.
    """
    base: dict[str, Any] = {"name": "py2many", "available": False, "reason": None, "files": []}
    cmd = py2many_command(command)
    if cmd is None:
        base["reason"] = (
            f"py2many is not installed; install the tested version (uv tool install py2many=={PY2MANY_TESTED}) "
            "or pass --py2many-cmd"
        )
        return base
    try:
        probe = subprocess.run(
            [*cmd, "--help"], capture_output=True, text=True, timeout=300, env=_scrubbed_env()
        )
    except (OSError, subprocess.SubprocessError) as exc:
        base["reason"] = f"cannot run py2many: {exc}"
        return base
    if probe.returncode != 0:
        base["reason"] = f"py2many --help failed: {probe.stderr.strip()[-200:]}"
        return base
    base["available"] = True
    for src in sources:
        with tempfile.TemporaryDirectory(prefix="python2rust-py2many-") as tmp:
            work = Path(tmp)
            (work / "in").mkdir()
            py = work / "in" / "case.py"
            py.write_text(src.text or "", encoding="utf-8")
            try:
                p = subprocess.run(
                    [*cmd, "--rust", "--outdir", str(work / "out"), str(py)],
                    capture_output=True, text=True, timeout=timeout, cwd=work, env=_scrubbed_env(),
                )  # fmt: skip
                rc = p.returncode
            except subprocess.TimeoutExpired:
                rc = None
            out = next((work / "out").glob("*.rs"), None) if (work / "out").is_dir() else None
            out = out or next(work.glob("*.rs"), None)
            text = out.read_text(encoding="utf-8", errors="replace") if out else ""
            usable, reason = False, None
            if rc is None:
                reason = "timeout"
            elif rc != 0 or text.strip() in ("", "FAILED"):
                reason = (
                    "no output" if not text.strip() or text.strip() == "FAILED" else f"exit {rc}"
                )
            else:
                fmt = ladder.rustfmt_run(text)
                usable = fmt["ok"] if fmt["available"] else False
                reason = (
                    None
                    if usable
                    else (
                        fmt.get("error")
                        or (
                            "rustfmt not found" if not fmt["available"] else "output does not parse"
                        )
                    )
                )
            base["files"].append({"file": src.display, "usable": usable, "reason": reason})
    usable_n = sum(f["usable"] for f in base["files"])
    base.update(files_total=len(sources), files_usable=usable_n)
    base["files_usable_pct"] = round(100.0 * usable_n / len(sources), 1) if sources else 0.0
    return base


def compare_baseline(current: dict[str, Any], path: str) -> dict[str, Any]:
    try:
        old = json.loads(Path(path).read_text(encoding="utf-8"))["metrics"]
    except OSError, ValueError, KeyError, TypeError:
        raise UsageError(
            f"--baseline {path} is not an `eval --json` document (or py2many)"
        ) from None
    deltas, regressions = {}, []
    for key, higher_better in DIRECTION.items():
        a, b = old.get(key), current.get(key)
        if a is None or b is None:
            continue
        deltas[key] = {"baseline": a, "current": b, "delta": round(b - a, 2)}
        if (b < a) if higher_better else (b > a):
            regressions.append(key)
    return {"kind": "file", "path": path, "deltas": deltas, "regressions": regressions}


def check_expected(current: dict[str, Any], expected: dict[str, dict[str, float]]) -> list[str]:
    failed = []
    for bound, op in (("min", lambda v, e: v < e), ("max", lambda v, e: v > e)):
        for key, limit in expected.get(bound, {}).items():
            value = current.get(key)
            if value is None or op(value, limit):
                failed.append(f"{key}={value} violates {bound} {limit}")
    return failed


def markdown(m: dict[str, Any], py2many: dict[str, Any] | None) -> str:
    def pct(part: Any, whole: int) -> str:
        return (
            "n/a (cargo missing)"
            if part is None
            else f"{part} / {whole} ({round(100.0 * part / whole, 1) if whole else 100.0}%)"
        )

    rows = [
        "| metric | value |",
        "|---|---:|",
        f"| files / Python lines | {m['files']} / {m['python_lines']} |",
        f"| functions total | {m['functions_total']} |",
        f"| functions translated (Rust output, no todo!()) | {m['functions_translated']} |",
        f"| **functions check-clean** (no todo!(), passes `cargo check`) | {pct(m['functions_check_clean'], m['functions_total'])} |",
        f"| files fully clean | {pct(m['files_fully_clean'], m['files'])} |",
        f"| open TODOs per 100 lines | {m['todos_per_100_lines']} |",
        f"| drift notes (may behave differently) | {m['drift_count']} |",
    ]
    rows += [
        f"| TODOs per 100 lines, `{k}` | {v} |" for k, v in m["todos_per_100_lines_by_code"].items()
    ]
    rows += [
        f"| files with Rust that parses (python2rust) | {m['files_with_parsing_rust']} / {m['files']} |"
    ]
    if py2many is not None:
        if py2many["available"]:
            rows.append(
                f"| files with usable output (py2many) | {py2many['files_usable']} / {py2many['files_total']} ({py2many['files_usable_pct']}%) |"
            )
        else:
            rows.append(f"| files with usable output (py2many) | n/a ({py2many['reason']}) |")
    return "\n".join(rows) + "\n"


def eval_corpus(
    corpus_dir: str,
    *,
    level: str,
    config_path: str | None,
    baseline: str | None,
    deps_from: str | None,
    offline: bool,
    timeout: float,
    target_dir: str | None,
    run_py2many_baseline: bool = False,
    py2many_cmd: str | None = None,
) -> tuple[dict[str, Any], int]:
    corpus = Path(corpus_dir)
    if not corpus.is_dir():
        raise UsageError(f"corpus directory does not exist: {corpus_dir}")
    expected = load_expected(corpus)
    sources = inputs.collect([corpus_dir])
    entries = ops.run_translate(sources, config_path)
    modules = ops.modules_for(sources, entries)
    ladder_doc = ladder.verify_units(
        modules, level, deps_from=deps_from, offline=offline, timeout=timeout, target_dir=target_dir
    )
    m = metrics(sources, entries, ladder_doc)
    base_doc: dict[str, Any] | None = None
    py2many: dict[str, Any] | None = None
    if baseline == "py2many":
        if not run_py2many_baseline:
            raise UsageError(
                "--baseline py2many runs py2many, which executes code derived from the corpus: add --run-py2many to confirm the corpus is trusted"
            )
        print(f"python2rust: warning: {PY2MANY_WARNING}", file=sys.stderr)
        py2many = run_py2many(sources, command=py2many_cmd)
        base_doc = {"kind": "py2many", **py2many}
    elif baseline:
        base_doc = compare_baseline(m, baseline)
    failed = check_expected(m, expected)
    regressions = base_doc["regressions"] if base_doc and base_doc["kind"] == "file" else []
    code = EXIT_OK
    if any(e["status"] == "internal_error" for e in entries):
        code = EXIT_INTERNAL
    elif failed or regressions:
        code = EXIT_FINDINGS
    files = [
        {
            "file": e["file"],
            "status": e["status"],
            "todos_open": sum(t["state"] == "open" for t in e["todos"]),
            "functions_total": e["stats"]["functions_total"],
        }
        for e in entries
    ]
    doc = ops.envelope(
        "eval",
        ok=code == EXIT_OK,
        level=level,
        corpus=corpus.as_posix(),
        metrics=m,
        expectations_failed=failed,
        baseline=base_doc,
        files=files,
        markdown=markdown(m, py2many),
    )
    return doc, code
