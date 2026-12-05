"""JSON Schemas (draft 2020-12) of every JSON document the CLI and the MCP server produce."""

from __future__ import annotations

from typing import Any

_DRAFT = "https://json-schema.org/draft/2020-12/schema"
_STR_OR_NULL = {"type": ["string", "null"]}
_INT = {"type": "integer"}


def _obj(props: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": props,
        "required": list(props) if required is None else required,
    }


_DEFS: dict[str, Any] = {
    "diagnostic": _obj(
        {
            "code": {"type": "string", "pattern": "^PY2RS[0-9]{3}$"},
            "severity": {"enum": ["error", "warning", "info"]},
            "message": {"type": "string"},
            "file": {"type": "string"},
            "line": _INT,
            "col": _INT,
            "construct": _STR_OR_NULL,
            "hint": _STR_OR_NULL,
        }
    ),
    "todo": _obj(
        {
            "id": {"type": "string"},
            "code": {"type": "string"},
            "file": {"type": "string"},
            "line": _INT,
            "python_snippet": {"type": "string"},
            "rust_context": {"type": "string"},
            "rust_line": _INT,
            "kind": {"type": "string"},
            "needs_review": {"type": "boolean"},
            "review_reason": _STR_OR_NULL,
            "rust_file": {
                **_STR_OR_NULL,
                "description": "Rust file to edit, null when not written.",
            },
            "hint": _STR_OR_NULL,
            "instruction": {"type": "string", "description": "The exact instruction for an agent."},
        }
    ),
    "stats": _obj(
        {
            k: _INT
            for k in (
                "functions_total",
                "functions_clean",
                "models_total",
                "models_clean",
                "todo_count",
            )
        }
    ),
    "file_result": _obj(
        {
            "file": {"type": "string"},
            "status": {"enum": ["clean", "todo", "error", "internal_error"]},
            "rust_path": _STR_OR_NULL,
            "rust": {**_STR_OR_NULL, "description": "Inline Rust, present unless -o wrote it."},
            "stats": {"$ref": "#/$defs/stats"},
            "diagnostics": {"type": "array", "items": {"$ref": "#/$defs/diagnostic"}},
            "todos": {"type": "array", "items": {"$ref": "#/$defs/todo"}},
            "notes": {"type": "array", "items": {"type": "string"}},
            "error": _STR_OR_NULL,
        }
    ),
    "summary": _obj(
        {
            "files": _INT,
            "files_clean": _INT,
            "files_with_todos": _INT,
            "files_failed": _INT,
            "functions_total": _INT,
            "functions_clean": _INT,
            "models_total": _INT,
            "models_clean": _INT,
            "todo_count": _INT,
            "needs_review_count": _INT,
            "error_count": _INT,
            "warning_count": _INT,
        }
    ),
    "check_error": _obj(
        {
            "file": _STR_OR_NULL,
            "rust_file": _STR_OR_NULL,
            "rust_line": {"type": ["integer", "null"]},
            "rust_col": {"type": ["integer", "null"]},
            "code": _STR_OR_NULL,
            "category": {"type": "string"},
            "message": {"type": "string"},
            "python_line": {"type": ["integer", "null"]},
            "mapped_by": {"enum": ["todo", "item", None]},
            "todo_id": _STR_OR_NULL,
        }
    ),
}


def _head(command: str, props: dict[str, Any]) -> dict[str, Any]:
    base = {
        "schema_version": {"const": 1},
        "command": {"const": command},
        "version": {"type": "string"},
    }
    return {
        "$schema": _DRAFT,
        "title": f"python2rust {command} --json",
        **_obj({**base, **props}),
        "$defs": _DEFS,
    }


_TRANSLATE_PROPS = {
    "ok": {"type": "boolean"},
    "summary": {"$ref": "#/$defs/summary"},
    "files": {"type": "array", "items": {"$ref": "#/$defs/file_result"}},
}

SCHEMAS: dict[str, dict[str, Any]] = {
    "translate": _head("translate", _TRANSLATE_PROPS),
    "todos": _head(
        "todos",
        {
            "ok": {"type": "boolean"},
            "count": _INT,
            "todos": {"type": "array", "items": {"$ref": "#/$defs/todo"}},
            "failed_files": {
                "type": "array",
                "items": _obj(
                    {
                        "file": {"type": "string"},
                        "status": {"type": "string"},
                        "error": _STR_OR_NULL,
                    }
                ),
            },
        },
    ),
    "coverage": _head(
        "coverage",
        {
            "ok": {"type": "boolean"},
            "totals": {
                **_DEFS["summary"],
                "properties": {
                    **_DEFS["summary"]["properties"],
                    "functions_clean_pct": {"type": "number"},
                    "models_clean_pct": {"type": "number"},
                },
                "required": [
                    *_DEFS["summary"]["required"],
                    "functions_clean_pct",
                    "models_clean_pct",
                ],
            },
            "todos_by_construct": {"type": "object", "additionalProperties": _INT},
            "todos_by_code": {"type": "object", "additionalProperties": _INT},
            "diagnostics_by_code": {"type": "object", "additionalProperties": _INT},
            "files": {
                "type": "array",
                "items": {
                    **_obj(
                        {
                            "file": {"type": "string"},
                            "status": {"type": "string"},
                            "diagnostics": _INT,
                        }
                    ),
                    "additionalProperties": _INT,
                },
            },
            "markdown": {"type": "string"},
        },
    ),
    "check": _head(
        "check",
        {
            "ok": {"type": "boolean"},
            "translation": {
                "oneOf": [
                    {"type": "null"},
                    _obj(
                        {
                            "summary": {"$ref": "#/$defs/summary"},
                            "files": {"type": "array", "items": {"$ref": "#/$defs/file_result"}},
                        }
                    ),
                ]
            },
            "cargo": _obj(
                {
                    "available": {"type": "boolean"},
                    "version": _STR_OR_NULL,
                    "status": {"enum": ["ok", "errors", "skipped", "failed"]},
                    "reason": _STR_OR_NULL,
                    "offline": {"type": "boolean"},
                    "errors": _INT,
                    "warnings": _INT,
                    "errors_by_category": {"type": "object", "additionalProperties": _INT},
                    "diagnostics": {"type": "array", "items": {"$ref": "#/$defs/check_error"}},
                    "scratch_dir": _STR_OR_NULL,
                }
            ),
        },
    ),
    "explain": _head(
        "explain",
        {
            "code": {"type": "string"},
            "summary": {"type": "string"},
            "documented": {"type": "boolean"},
            "why": {"type": "string"},
            "fix": {"type": "string"},
            "example": {
                "oneOf": [
                    {"type": "null"},
                    _obj(
                        {
                            "python": {"type": "string"},
                            "rust_before": {"type": "string"},
                            "rust_after": {"type": "string"},
                        }
                    ),
                ]
            },
        },
    ),
    "constructs": _head(
        "constructs",
        {
            "constructs": {
                "type": "array",
                "items": _obj(
                    {
                        "id": {"type": "string"},
                        "description": {"type": "string"},
                        "status": {"enum": ["supported", "partial", "planned", "todo-by-design"]},
                        "phase": {"type": "string"},
                        "note": {"type": "string"},
                    }
                ),
            }
        },
    ),
    "doctor": _head(
        "doctor",
        {
            "ok": {"type": "boolean"},
            "checks": {
                "type": "array",
                "items": _obj(
                    {
                        "name": {"type": "string"},
                        "status": {"enum": ["ok", "warn", "fail"]},
                        "detail": {"type": "string"},
                        "required": {"type": "boolean"},
                    }
                ),
            },
        },
    ),
    "skill": _head("skill", {"name": {"type": "string"}, "text": {"type": "string"}}),
    "schema": _head("schema", {"schemas": {"type": "array", "items": {"type": "string"}}}),
    "error": {
        "$schema": _DRAFT,
        "title": "python2rust error document (any command, exit 2 or 3)",
        **_obj(
            {
                "schema_version": {"const": 1},
                "ok": {"const": False},
                "error": {
                    **_obj(
                        {
                            "kind": {"enum": ["usage", "internal", "missing_dependency"]},
                            "message": {"type": "string"},
                        }
                    ),
                    "additionalProperties": True,
                },
            }
        ),
    },
}
