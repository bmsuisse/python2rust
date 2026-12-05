"""JSON Schemas of the workflow documents: init (questions and apply), plan, next, done, status."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from python2rust.workflow.state import PHASES, TIERS

_STR = {"type": "string"}
_STR_OR_NULL = {"type": ["string", "null"]}
_INT = {"type": "integer"}
_STRS = {"type": "array", "items": _STR}

_NEXT_COMMAND = {
    **_STR_OR_NULL,
    "description": "The exact command to run next; null when complete.",
}


def build(
    head: Callable[[str, dict[str, Any]], dict[str, Any]], obj: Callable[..., dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """The schemas, built with schemas.py's `_head` and `_obj` helpers."""
    question = obj(
        {
            "id": _STR,
            "question": _STR,
            "why_it_matters": _STR,
            "kind": {"enum": ["choice", "multi", "list", "int", "text"]},
            "options": {
                "type": "array",
                "items": obj({"value": _STR, "label": _STR, "consequence": _STR}),
            },
            "default": {"description": "A string, integer or list of strings, by kind."},
            "ask_human": {
                "type": "boolean",
                "description": "true: a human must decide; the agent never answers it for them.",
            },
            "only_if": {
                "type": ["object", "null"],
                "description": "{question id: [values]}: ask only when all of these hold.",
            },
            "pattern": _STR_OR_NULL,
        }
    )
    coverage = obj(
        {
            "functions_total": _INT,
            "functions_no_todo": _INT,
            "models_total": _INT,
            "models_no_todo": _INT,
            "todo_count": _INT,
            "no_todo_pct": {"type": ["number", "null"]},
            "needs_review_todos": {"type": "array", "items": {"type": "object"}},
            "translate_errors": _STRS,
        }
    )
    difficulty = obj(
        {"score": _INT, "level": {"enum": ["easy", "medium", "hard"]}, "reasons": _STRS}
    )
    risk = obj(
        {
            "areas": _STRS,
            "dynamic": _STRS,
            "io": _STRS,
            "review_pattern_hits": _STRS,
            "cycle": {"type": "boolean"},
        }
    )
    unit = obj(
        {
            "id": _STR,
            "order": _INT,
            "level": _INT,
            "modules": _STRS,
            "files": _STRS,
            "depends_on": _STRS,
            "depends_on_python": _STRS,
            "size": obj({"lines": _INT, "functions": _INT, "classes": _INT}),
            "async_functions": _INT,
            "try_blocks": _INT,
            "except_handlers": _INT,
            "exception_classes": _STRS,
            "third_party": _STRS,
            "stdlib": _STRS,
            "tests": _STRS,
            "coverage": coverage,
            "risk": risk,
            "difficulty": difficulty,
        }
    )
    brief_unit = obj(
        {
            k: unit["properties"][k]
            for k in (
                "id",
                "order",
                "modules",
                "files",
                "depends_on",
                "depends_on_python",
                "tests",
                "difficulty",
                "risk",
                "size",
                "coverage",
            )
        }
    )
    todo_ref = {
        "type": "object",
        "description": "a needs_review item: id, file, line, reason, unit, state",
    }
    missing = obj(
        {"rung": _STR, "file": _STR, "reason": _STR},
        ["rung", "file", "reason"],
    )
    return {
        "init-questions": head(
            "init",
            {
                "mode": {"const": "questions"},
                "ok": {"type": "boolean"},
                "instructions": _STR,
                "questions": {"type": "array", "items": question},
            },
        ),
        "init": head(
            "init",
            {
                "mode": {"const": "apply"},
                "ok": {"type": "boolean"},
                "project": _STR,
                "files_written": _STRS,
                "answers": {"type": "object"},
                "answer_sources": {
                    "type": "object",
                    "additionalProperties": {"enum": ["answer", "default", "skipped"]},
                },
                "needs_human_confirmation": {
                    **_STRS,
                    "description": "ask_human questions that took the default.",
                },
                "warnings": _STRS,
                "kept_done": _STRS,
                "next_command": _NEXT_COMMAND,
            },
        ),
        "plan": head(
            "plan",
            {
                "ok": {"type": "boolean"},
                "sources": _STRS,
                "core": obj({"name": _STR}),
                "summary": obj(
                    {
                        "modules": _INT,
                        "units": _INT,
                        "cycles": _INT,
                        "files_unparsable": _INT,
                        "tests_found": _INT,
                        "kept_python": _INT,
                        "estimated_no_todo_pct": {"type": ["number", "null"]},
                    }
                ),
                "cycles": {"type": "array", "items": _STRS},
                "order": _STRS,
                "units": {"type": "array", "items": unit},
                "kept_python": _STRS,
                "unparsable": {"type": "array", "items": obj({"file": _STR, "error": _STR})},
                "third_party": _STRS,
                "files_sha256": {"type": "object", "additionalProperties": _STR},
                "warnings": _STRS,
            },
        ),
        "next": head(
            "next",
            {
                "ok": {"type": "boolean"},
                "complete": {"type": "boolean"},
                "unit": {"anyOf": [brief_unit, {"type": "null"}]},
                "remaining": _INT,
                "decisions": {"type": "array", "items": obj({"id": _STR, "decision": _STR})},
                "mapping_notes": {
                    "anyOf": [
                        obj(
                            {
                                "types": _STRS,
                                "crates": {
                                    "type": "array",
                                    "items": obj({"python": _STR, "rust": _STR}),
                                },
                                "unmapped_imports": _STRS,
                                "exception_classes": _STRS,
                            }
                        ),
                        {"type": "null"},
                    ]
                },
                "open_questions": _STRS,
                "commands": {
                    "type": "array",
                    "items": obj({"step": _STR, "purpose": _STR, "command": _STR}),
                },
                "acceptance": _STRS,
                "porting_md": _STR,
                "markdown": _STR,
            },
        ),
        "done": head(
            "done",
            {
                "ok": {"type": "boolean"},
                "unit": _STR,
                "recorded": {"type": "boolean"},
                "tier": {
                    "enum": [*TIERS, None],
                    "description": "What actually ran and passed (null when not recorded).",
                },
                "requested_tier": {"enum": ["draft", "verified", "production"]},
                "reviewed": {"type": "boolean"},
                "next_command": _NEXT_COMMAND,
                "level": _STR,
                "required_rungs": _STRS,
                "rungs": {"type": "object", "additionalProperties": _STR},
                "missing": {"type": "array", "items": missing},
                "not_verified": {
                    "type": "array",
                    "items": obj(
                        {"rung": _STR, "reason": _STR, "command": _STR}, ["rung", "reason"]
                    ),
                },
                "caveats": _STRS,
                "review_pending": {"type": "array", "items": todo_ref},
            },
        ),
        "status": head(
            "status",
            {
                "ok": {"type": "boolean"},
                "project": _STR,
                "phase": {"enum": list(PHASES)},
                "current_unit": _STR_OR_NULL,
                "blockers": _STRS,
                "next_command": _NEXT_COMMAND,
                "open_questions": {"type": "array", "items": {"type": "object"}},
                "review_queue": obj(
                    {"todos": {"type": "array", "items": todo_ref}, "units": _STRS}
                ),
                "progress": obj(
                    {
                        "units_total": _INT,
                        "units_done": _INT,
                        "units_pending": _INT,
                        "units_with_caveats": _INT,
                        "tier": _STR_OR_NULL,
                        "units_by_tier": {"type": "object", "additionalProperties": _INT},
                        "units_below_requested_tier": _INT,
                    }
                ),
                "warnings": _STRS,
            },
        ),
    }
