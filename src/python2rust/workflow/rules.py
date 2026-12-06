"""Persistent project porting rules (`python2rust rules add|list|rm`).

Every human correction ("use `rust_decimal::Decimal` for money", "map `UserNotFound` to 404
via `ApiError::not_found`") is stored deterministically in `.python2rust/rules.json` (and
optionally read from `[rules]` in `python2rust.toml`) and automatically injected into every
subsequent `AgentFixer` prompt, parity-repair prompt, cleanup prompt, and unit brief so the
agent never wastes tokens repeating the same mistake.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from python2rust.agent.patches import STATE_DIR
from python2rust.errors import UsageError

RULES_FILE = "rules.json"
_VALID_SCOPE = re.compile(r"^(?:global|(?:file|fn|route):.+)$")


@dataclass(frozen=True)
class Rule:
    id: str
    text: str
    scope: str = "global"
    source: str = "human"  # "human" | "config"

    def as_dict(self) -> dict[str, str]:
        return {"id": self.id, "text": self.text, "scope": self.scope, "source": self.source}


def _rules_path(project: str | Path) -> Path:
    return Path(project) / STATE_DIR / RULES_FILE


def _read_store(project: str | Path) -> list[dict[str, str]]:
    path = _rules_path(project)
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise UsageError(f"invalid rules store {path}: {exc}") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("rules"), list):
        raise UsageError(f"invalid rules store {path}: expected {{'rules': [...]}}")
    return [
        {
            "id": str(r["id"]),
            "text": str(r["text"]),
            "scope": str(r.get("scope", "global")),
            "source": str(r.get("source", "human")),
        }
        for r in raw["rules"]
        if isinstance(r, dict) and r.get("id") and r.get("text")
    ]


def _write_store(project: str | Path, rules: Sequence[dict[str, str]]) -> None:
    path = _rules_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"schema_version": 1, "rules": list(rules)}
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _config_rules(config_path: str | Path | None) -> list[Rule]:
    if not config_path:
        return []
    p = Path(config_path)
    if not p.is_file():
        return []
    try:
        data = tomllib.loads(p.read_text(encoding="utf-8"))
    except OSError, tomllib.TOMLDecodeError:
        return []
    section = data.get("rules")
    if not isinstance(section, dict):
        return []
    items = section.get("items") or section.get("rules") or []
    if not isinstance(items, list):
        return []
    out: list[Rule] = []
    for idx, item in enumerate(items, 1):
        if isinstance(item, str) and item.strip():
            out.append(Rule(id=f"CFG{idx:03d}", text=item.strip(), scope="global", source="config"))
        elif isinstance(item, dict) and str(item.get("text", "")).strip():
            out.append(
                Rule(
                    id=f"CFG{idx:03d}",
                    text=str(item["text"]).strip(),
                    scope=str(item.get("scope", "global")),
                    source="config",
                )
            )
    return out


def _matches_scope(
    rule_scope: str, *, file: str | None, function: str | None, route: str | None
) -> bool:
    if rule_scope == "global":
        return True
    if rule_scope.startswith("file:") and file is not None:
        target = rule_scope.removeprefix("file:")
        return file == target or file.endswith("/" + target) or Path(file).name == target
    if rule_scope.startswith("fn:") and function is not None:
        target = rule_scope.removeprefix("fn:")
        return function == target or function.endswith("." + target)
    if rule_scope.startswith("route:") and route is not None:
        target = rule_scope.removeprefix("route:")
        return target in route
    return False


def load_rules(
    project: str | Path,
    *,
    config_path: str | Path | None = None,
    file: str | None = None,
    function: str | None = None,
    route: str | None = None,
) -> list[Rule]:
    """Load persisted human rules + optional config rules, filtered by scope when given."""
    stored = [Rule(**r) for r in _read_store(project)]
    all_rules = [*stored, *_config_rules(config_path)]
    if file is None and function is None and route is None:
        return all_rules
    return [
        r for r in all_rules if _matches_scope(r.scope, file=file, function=function, route=route)
    ]


def add_rule(project: str | Path, text: str, *, scope: str = "global") -> Rule:
    """Persist a human rule in `.python2rust/rules.json` (idempotent on `(scope, text)`)."""
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        raise UsageError("rule text cannot be empty")
    scope = scope.strip() or "global"
    if not _VALID_SCOPE.match(scope):
        raise UsageError(
            f"invalid rule scope {scope!r}; use 'global', 'file:<path>', 'fn:<name>', or 'route:<path>'"
        )
    existing = _read_store(project)
    for row in existing:
        if row["scope"] == scope and row["text"] == cleaned:
            return Rule(**row)
    used_nums = [
        int(m.group(1)) for r in existing if (m := re.fullmatch(r"R(\d+)", r["id"])) is not None
    ]
    next_id = f"R{(max(used_nums, default=0) + 1):03d}"
    rule = Rule(id=next_id, text=cleaned, scope=scope, source="human")
    existing.append(rule.as_dict())
    _write_store(project, existing)
    return rule


def remove_rule(project: str | Path, rule_id: str) -> Rule:
    """Remove a human rule by ID from `.python2rust/rules.json`."""
    existing = _read_store(project)
    for idx, row in enumerate(existing):
        if row["id"] == rule_id:
            removed = Rule(**existing.pop(idx))
            _write_store(project, existing)
            return removed
    raise UsageError(f"rule {rule_id!r} not found in {_rules_path(project)}")


def format_rules_for_prompt(rules: Sequence[Rule], *, max_rules: int = 20) -> list[str]:
    """Compact bullet lines for LLM prompts (zero bloat)."""
    return [f"- [{r.id}] ({r.scope}) {r.text}" for r in rules[:max_rules]]


def rules_doc(
    action: str,
    rules: Sequence[Rule],
    *,
    project: str | Path,
    changed: Rule | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "action": action,
        "project": str(Path(project)),
        "count": len(rules),
        "rules": [r.as_dict() for r in rules],
    }
    if changed is not None:
        out["rule"] = changed.as_dict()
    return out
