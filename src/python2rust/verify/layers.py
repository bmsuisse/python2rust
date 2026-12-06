"""Monotonic architectural ratchets for Rust backend ports: layering (`layers`) and fallbacks (`fallbacks`).

Prevents flat-port structural sprawl by enforcing `routes -> handlers -> services -> domain/infra`:
- R1 (`http-in-domain`): library/domain files outside `handlers/`, `routes/`, `bin/` must not import HTTP framework types (`axum`, `actix_web`), except an explicit allowlist (e.g. `api_error.rs`, `caller.rs`).
- R2 (`db-in-http`): HTTP layer files (`handlers/`, `routes/`, `models/`) must not touch database pools or run SQL directly (`sqlx`, `tokio_postgres`, `database_pool`, `.query(`, `.execute(`).
- R4 (`logic-in-routes`): route-table files (`routes/`) must be pure wiring — no `match`, `if`, or `.await`.

Ratchet ceilings live in a JSON baseline file and only move down (`--update` refuses to raise any
file's ceiling; `--max 0` is the cutover gate).
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from python2rust.agent import rustlex
from python2rust.errors import UsageError

_TEST_MOD = re.compile(
    r"#\[cfg\((?:all\()?test\b[^\]]*\)\]\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+\w+\s*\{"
)
_R1 = re.compile(r"\buse\s+(?:axum|actix_web)(?:_\w+)?\b|\b(?:axum|actix_web)(?:_\w+)?::")
_R2 = re.compile(r"\b(?:database_pool|tokio_postgres|sqlx|PgPool)\b|\.(?:query|execute)\s*\(")
_R4 = re.compile(r"\b(?:match|if)\b|\.await\b")

DEFAULT_R1_ALLOW_NAMES = frozenset(
    {
        "api_error.rs",
        "api_query.rs",
        "caller.rs",
        "pydantic_json.rs",
        "http_hardening.rs",
        "telemetry.rs",
        "test_http.rs",
    }
)
DEFAULT_FALLBACK_PATTERN = (
    r"(?<![\w.])fallback\(\s*State\b"
    r"|\bcompatibility\s*\.\s*forward\b"
    r"|\bforward_to_python\b"
    r"|\b\w*(?:unavailable_or_forward|needs_python)\("
)


def _strip_code(source: str) -> str:
    """Return non-test Rust code with comments and string literals replaced by spaces."""
    if m := _TEST_MOD.search(source):
        source = source[: m.start()]
    toks = rustlex.lex(source, strict=False)
    buf = list(source)
    for t in toks:
        if t.kind in ("string", "char", "comment"):
            for i in range(t.start, t.end):
                if buf[i] != "\n":
                    buf[i] = " "
    return "".join(buf)


def _is_test_file(rel: Path) -> bool:
    name = rel.name
    return (
        name.endswith(("_tests.rs", "_fixture.rs"))
        or name == "tests.rs"
        or "tests" in rel.parts[:-1]
    )


def _iter_rust_files(root: Path) -> list[tuple[str, Path, Path]]:
    """Yield `(key, rel_within_src_or_root, abs_path)` for every non-test `.rs` file under `root`."""
    root = root.resolve()
    if not root.exists():
        raise UsageError(f"path does not exist: {root}")
    if root.is_file():
        return [(root.name, Path(root.name), root)]
    out: list[tuple[str, Path, Path]] = []
    for path in sorted(root.rglob("*.rs")):
        rel = path.relative_to(root)
        if any(part in ("target", ".git", ".python2rust") for part in rel.parts):
            continue
        if _is_test_file(rel):
            continue
        out.append((rel.as_posix(), rel, path))
    return out


def _layer_of(rel: Path) -> str | None:
    for part in rel.parts[:-1]:
        if part in ("routes", "handlers", "services", "models"):
            return part
    return None


def _is_bin_path(rel: Path, abs_path: Path) -> bool:
    if "bin" in rel.parts[:-1] or rel.name == "main.rs":
        return True
    # Binary-only crate (`src/main.rs` exists and `src/lib.rs` does not): HTTP server code.
    for parent in abs_path.parents:
        if parent.name == "src":
            return (parent / "main.rs").is_file() and not (parent / "lib.rs").is_file()
    return False


def scan_layers(
    root: Path,
    *,
    r1_allow: set[str] | frozenset[str] = frozenset(),
) -> dict[str, dict[str, int]]:
    """Count R1, R2, R4 layering violations per Rust file under `root`."""
    allowed = set(DEFAULT_R1_ALLOW_NAMES) | set(r1_allow)
    found: dict[str, dict[str, int]] = {"r1": {}, "r2": {}, "r4": {}}
    for key, rel, abs_path in _iter_rust_files(root):
        try:
            code = _strip_code(abs_path.read_text(encoding="utf-8"))
        except OSError:
            continue
        layer = _layer_of(rel)
        is_http_layer = layer in ("handlers", "routes") or _is_bin_path(rel, abs_path)
        if (
            not is_http_layer
            and key not in allowed
            and rel.name not in allowed
            and (n := len(_R1.findall(code)))
        ):
            found["r1"][key] = n
        if layer in ("handlers", "routes", "models") and (n := len(_R2.findall(code))):
            found["r2"][key] = n
        if layer == "routes" and (n := len(_R4.findall(code))):
            found["r4"][key] = n
    return found


def check_layers(
    root: Path,
    *,
    baseline_path: Path | None = None,
    update: bool = False,
    max_total: int | None = None,
    r1_allow: set[str] | frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Run the layering ratchet check; returns a structured report."""
    found = scan_layers(root, r1_allow=r1_allow)
    totals = {rule: sum(files.values()) for rule, files in found.items()}
    total_hits = sum(totals.values())
    problems: list[dict[str, Any]] = []

    ratchet: dict[str, dict[str, int]] | None = None
    if baseline_path is not None:
        if baseline_path.is_file():
            try:
                ratchet = json.loads(baseline_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise UsageError(f"invalid baseline file {baseline_path}: {exc}") from exc
        elif not update:
            raise UsageError(f"baseline file does not exist: {baseline_path}")

    if max_total is not None and total_hits > max_total:
        problems.append(
            {
                "rule": "total",
                "file": None,
                "count": total_hits,
                "ceiling": max_total,
                "message": f"total layering hits ({total_hits}) exceed --max {max_total}",
            }
        )
    if ratchet is not None:
        for rule in ("r1", "r2", "r4"):
            ceilings = ratchet.get(rule, {})
            for file, n in sorted(found[rule].items()):
                allowed_n = int(ceilings.get(file, 0))
                if n > allowed_n:
                    problems.append(
                        {
                            "rule": rule,
                            "file": file,
                            "count": n,
                            "ceiling": allowed_n,
                            "message": f"{rule} {file}: {n} hit(s), ratchet allows {allowed_n}",
                        }
                    )
    elif max_total is None and total_hits > 0:
        for rule in ("r1", "r2", "r4"):
            for file, n in sorted(found[rule].items()):
                problems.append(
                    {
                        "rule": rule,
                        "file": file,
                        "count": n,
                        "ceiling": 0,
                        "message": f"{rule} {file}: {n} hit(s)",
                    }
                )

    updated = False
    if update and baseline_path is not None and not problems:
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(
            json.dumps(found, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        updated = True

    return {
        "ok": not problems,
        "root": str(root),
        "totals": totals,
        "total_hits": total_hits,
        "counts": found,
        "problems": problems,
        "updated": updated,
    }


def check_fallbacks(
    root: Path,
    *,
    pattern: str = DEFAULT_FALLBACK_PATTERN,
    baseline_path: Path | None = None,
    update: bool = False,
    max_total: int | None = None,
) -> dict[str, Any]:
    """Count Python hand-back sites per file with a monotonic ratchet (`--max 0` at cutover)."""
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        raise UsageError(f"invalid fallback regex: {exc}") from exc

    counts: Counter[str] = Counter()
    for key, _rel, abs_path in _iter_rust_files(root):
        try:
            code = _strip_code(abs_path.read_text(encoding="utf-8"))
        except OSError:
            continue
        hits = sum(1 for m in regex.finditer(code) if not code[: m.start()].rstrip().endswith("fn"))
        if hits:
            counts[key] = hits

    by_file = dict(sorted(counts.items()))
    total = sum(by_file.values())
    problems: list[dict[str, Any]] = []

    ratchet: dict[str, int] | None = None
    if baseline_path is not None:
        if baseline_path.is_file():
            try:
                ratchet = json.loads(baseline_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise UsageError(f"invalid fallback baseline {baseline_path}: {exc}") from exc
        elif not update:
            raise UsageError(f"baseline file does not exist: {baseline_path}")

    if max_total is not None and total > max_total:
        problems.append(
            {
                "file": None,
                "count": total,
                "ceiling": max_total,
                "message": f"total Python fallback sites ({total}) exceed --max {max_total}",
            }
        )
    if ratchet is not None:
        for file, n in by_file.items():
            allowed_n = int(ratchet.get(file, 0))
            if n > allowed_n:
                problems.append(
                    {
                        "file": file,
                        "count": n,
                        "ceiling": allowed_n,
                        "message": f"{file}: {n} fallback site(s), ratchet allows {allowed_n}",
                    }
                )
    elif max_total is None and total > 0:
        for file, n in by_file.items():
            problems.append(
                {
                    "file": file,
                    "count": n,
                    "ceiling": 0,
                    "message": f"{file}: {n} fallback site(s)",
                }
            )

    updated = False
    if update and baseline_path is not None and not problems:
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(
            json.dumps(by_file, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        updated = True

    return {
        "ok": not problems,
        "root": str(root),
        "total_sites": total,
        "by_file": by_file,
        "problems": problems,
        "updated": updated,
    }
