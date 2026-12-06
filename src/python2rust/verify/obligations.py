"""Unified cutover obligations ledger (`python2rust obligations check|list|waive|attest`).

Collects every readiness obligation required before cutting over from Python to Rust:
1. OpenAPI route parity: every `METHOD /path` in `--openapi` has passing replay evidence in
   `--replay-dir` (`last-replay.json`), unless explicitly waived or attested by a human.
2. Layering gate: 0 violations from `python2rust layers` (R1/R2/R4) on `--rust-dir`.
3. Fallback gate: 0 Python strangler-fig fallback sites (`python2rust fallbacks`) on `--rust-dir`.
4. Static review gate: 0 critical/high BeautifulRust/Axum findings (`python2rust review`).

Security invariant: `waive` and `attest` are CLI-only human decisions persisted in
`.python2rust/obligations.json` with an explicit `--by` and `--reason`/`--evidence`.
No MCP tool may waive or attest an obligation.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from python2rust.agent import idiom_review
from python2rust.agent.patches import STATE_DIR
from python2rust.errors import UsageError
from python2rust.verify import layers

OBLIGATIONS_FILE = "obligations.json"
_HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "options"})


def _ledger_path(project: str | Path) -> Path:
    return Path(project) / STATE_DIR / OBLIGATIONS_FILE


def load_ledger(project: str | Path) -> dict[str, dict[str, Any]]:
    """Read `.python2rust/obligations.json` mapping obligation ID -> human waiver/attestation."""
    path = _ledger_path(project)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise UsageError(f"invalid obligations ledger {path}: {exc}") from exc
    entries = raw.get("entries") if isinstance(raw, dict) else None
    if not isinstance(entries, dict):
        raise UsageError(f"invalid obligations ledger {path}: expected {{'entries': {{...}}}}")
    return {str(k): dict(v) for k, v in entries.items() if isinstance(v, Mapping)}


def _write_ledger(project: str | Path, entries: Mapping[str, Mapping[str, Any]]) -> None:
    path = _ledger_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"schema_version": 1, "entries": {k: dict(v) for k, v in sorted(entries.items())}}
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def waive_obligation(
    project: str | Path, obligation_id: str, *, reason: str, by: str
) -> dict[str, Any]:
    """Record a human waiver for `obligation_id`."""
    oid = obligation_id.strip()
    reason_clean = reason.strip()
    by_clean = by.strip()
    if not oid:
        raise UsageError("obligation ID cannot be empty")
    if not reason_clean:
        raise UsageError("--reason is required to waive an obligation")
    if not by_clean:
        raise UsageError("--by is required to record who waived the obligation")
    entries = load_ledger(project)
    entry = {"id": oid, "kind": "waived", "reason": reason_clean, "by": by_clean}
    entries[oid] = entry
    _write_ledger(project, entries)
    return entry


def attest_obligation(
    project: str | Path, obligation_id: str, *, evidence: str, by: str
) -> dict[str, Any]:
    """Record a human attestation with explicit evidence for `obligation_id`."""
    oid = obligation_id.strip()
    ev_clean = evidence.strip()
    by_clean = by.strip()
    if not oid:
        raise UsageError("obligation ID cannot be empty")
    if not ev_clean:
        raise UsageError("--evidence is required to attest an obligation")
    if not by_clean:
        raise UsageError("--by is required to record who attested the obligation")
    entries = load_ledger(project)
    entry = {"id": oid, "kind": "attested", "evidence": ev_clean, "by": by_clean}
    entries[oid] = entry
    _write_ledger(project, entries)
    return entry


def _openapi_routes(openapi_path: Path) -> list[str]:
    if not openapi_path.is_file():
        raise UsageError(f"OpenAPI spec not found: {openapi_path}")
    try:
        spec = json.loads(openapi_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise UsageError(f"invalid OpenAPI JSON {openapi_path}: {exc}") from exc
    routes: list[str] = []
    for raw_path, item in sorted((spec.get("paths") or {}).items()):
        if not isinstance(item, Mapping):
            continue
        for method in sorted(item):
            if method.lower() in _HTTP_METHODS:
                routes.append(f"{method.upper()} {raw_path}")
    return routes


def _replay_evidence(replay_dir: Path) -> tuple[set[str], set[str], int]:
    summary_path = replay_dir / "last-replay.json" if replay_dir.is_dir() else replay_dir
    if not summary_path.is_file():
        return set(), set(), 0
    try:
        data = json.loads(summary_path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return set(), set(), 0
    passed = {str(r) for r in data.get("routes_passed") or ()}
    failed = {str(r) for r in data.get("routes_failed") or ()}
    failed_cases = int(data.get("failed", 0))
    return passed, failed, failed_cases


def check_obligations(
    project: str | Path,
    *,
    openapi: Path | None = None,
    replay_dir: Path | None = None,
    rust_dir: Path | None = None,
    review_profile: str = "application",
) -> dict[str, Any]:
    """Evaluate all cutover obligations and apply human waivers/attestations."""
    ledger = load_ledger(project)
    items: list[dict[str, Any]] = []

    def _finalize(
        oid: str, category: str, description: str, satisfied: bool, detail: str
    ) -> dict[str, Any]:
        human = ledger.get(oid)
        if satisfied:
            status = "satisfied"
        elif human is not None:
            status = str(human["kind"])  # "waived" | "attested"
        else:
            status = "open"
        row: dict[str, Any] = {
            "id": oid,
            "category": category,
            "description": description,
            "status": status,
            "detail": detail,
        }
        if human is not None:
            row["resolution"] = human
        return row

    passed_routes: set[str] = set()
    failed_routes: set[str] = set()
    failed_cases = 0
    if replay_dir is not None:
        passed_routes, failed_routes, failed_cases = _replay_evidence(replay_dir)
        items.append(
            _finalize(
                "gate:replay",
                "replay",
                "All recorded replay cases pass",
                failed_cases == 0
                and (bool(passed_routes) or (replay_dir / "last-replay.json").is_file()),
                (
                    f"{len(passed_routes)} route(s) passed, 0 failed"
                    if failed_cases == 0 and (replay_dir / "last-replay.json").is_file()
                    else (
                        f"{failed_cases} replay case(s) failing"
                        if failed_cases
                        else "no replay run recorded yet (run `python2rust replay`)"
                    )
                ),
            )
        )

    if openapi is not None:
        for route in _openapi_routes(openapi):
            oid = f"route:{route}"
            if route in failed_routes:
                sat, detail = False, "recorded replay case failed"
            elif route in passed_routes:
                sat, detail = True, "verified by passing replay case"
            else:
                sat, detail = False, "no passing replay case covers this route"
            items.append(_finalize(oid, "route", f"Replay parity for `{route}`", sat, detail))

    if rust_dir is not None:
        layer_res = layers.check_layers(rust_dir, max_total=0)
        layer_hits = int(layer_res["total_hits"])
        items.append(
            _finalize(
                "gate:layers",
                "layers",
                "Zero Axum layering violations (R1/R2/R4)",
                layer_hits == 0,
                f"{layer_hits} layering violation(s)",
            )
        )
        fb_res = layers.check_fallbacks(rust_dir, max_total=0)
        fb_hits = int(fb_res["total_sites"])
        items.append(
            _finalize(
                "gate:fallbacks",
                "fallbacks",
                "Zero strangler-fig Python fallback sites",
                fb_hits == 0,
                f"{fb_hits} fallback site(s) remaining",
            )
        )
        rev_res = idiom_review.review_paths([rust_dir], profile=review_profile)
        by_sev = rev_res["by_severity"]
        blockers = int(by_sev.get("critical", 0)) + int(by_sev.get("high", 0))
        items.append(
            _finalize(
                "gate:review",
                "review",
                f"Zero critical/high static review findings ({review_profile})",
                blockers == 0,
                f"{blockers} critical/high finding(s) ({rev_res['finding_count']} total)",
            )
        )

    open_items = [i for i in items if i["status"] == "open"]
    satisfied_count = sum(i["status"] == "satisfied" for i in items)
    waived_count = sum(i["status"] == "waived" for i in items)
    attested_count = sum(i["status"] == "attested" for i in items)
    return {
        "ok": len(open_items) == 0,
        "project": str(Path(project)),
        "totals": {
            "total": len(items),
            "satisfied": satisfied_count,
            "waived": waived_count,
            "attested": attested_count,
            "open": len(open_items),
        },
        "obligations": items,
        "open": open_items,
    }
