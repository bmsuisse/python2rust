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


_NULL_INT = {"type": ["integer", "null"]}
# functions_check_clean is the headline: Rust output, no todo!(), passes cargo check; null when
# the ladder did not reach (or could not run) `check`. "no TODO" alone is functions_no_todo.
_VERIFY_TOTALS: dict[str, Any] = {
    "functions_translated": _NULL_INT,
    "functions_check_pass": _NULL_INT,
    "functions_check_clean": _NULL_INT,
    "functions_check_clean_pct": {"type": ["number", "null"]},
    "functions_unverified": _NULL_INT,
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
            "state": {
                "enum": ["open", "patched"],
                "description": "patched: a stored patch is applied.",
            },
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
            "patches": {"type": "array", "items": {"$ref": "#/$defs/patch_report"}},
            "notes": {"type": "array", "items": {"type": "string"}},
            "error": _STR_OR_NULL,
        }
    ),
    "patch_report": _obj(
        {
            "todo_id": {"type": "string"},
            "status": {
                "enum": ["applied", "failed", "stale", "orphaned", "not-applied-unverified"]
            },
            "detail": _STR_OR_NULL,
        }
    ),
    "summary": _obj(
        {
            "files": _INT,
            "files_clean": _INT,
            "files_with_todos": _INT,
            "files_failed": _INT,
            "functions_total": _INT,
            "functions_no_todo": _INT,
            "models_total": _INT,
            "models_no_todo": _INT,
            "todo_count": _INT,
            "todos_patched": _INT,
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
            "level": {"enum": ["error", "warning"]},
            "mapped_by": {
                "enum": ["source_map", "approximate", None],
                "description": "source_map is exact; approximate is a heuristic (no source map).",
            },
            "item": _STR_OR_NULL,
            "todo_id": _STR_OR_NULL,
        }
    ),
    "contract_side": {
        "type": "object",
        "properties": {
            "source": {"enum": ["file", "crate", "command"]},
            "path": {"type": "string"},
            "openapi": _STR_OR_NULL,
            "paths": _INT,
            "operations": _INT,
        },
        "required": ["source", "path", "openapi", "paths", "operations"],
    },
    "contract_finding": _obj(
        {
            "code": {"type": "string", "pattern": "^PY2RS-C[0-9]{3}$"},
            "severity": {"enum": ["error", "warning"]},
            "operation": {
                **_STR_OR_NULL,
                "description": "`METHOD /path`, null for path-level findings.",
            },
            "message": {"type": "string"},
            "python": {**_STR_OR_NULL, "description": "JSON pointer into the Python document."},
            "rust": {**_STR_OR_NULL, "description": "JSON pointer into the Rust document."},
        }
    ),
    "rung": _obj(
        {
            "status": {"enum": ["pass", "fail", "skipped", "unverified"]},
            "errors": _INT,
            "detail": _STR_OR_NULL,
        },
        ["status", "errors", "detail"],
    ),
    "function_verdict": _obj(
        {
            "function": {"type": "string"},
            "kind": {"enum": ["function", "module"]},
            "py_line": {"type": ["integer", "null"]},
            "has_item": {"type": "boolean"},
            "has_todo": {"type": "boolean"},
            "rungs": {
                "type": "object",
                "additionalProperties": {"enum": ["pass", "fail", "skipped", "unverified"]},
            },
            "highest_rung": {"enum": ["parse", "fmt", "check", "clippy", "test", None]},
            "check_clean": {
                "type": "boolean",
                "description": "Rust output exists, no todo!() left, and cargo check passes.",
            },
            "messages": {"type": "array", "items": {"type": "string"}},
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
            "level": {"enum": ["parse", "fmt", "check", "clippy", "test", None]},
            "totals": {
                **_DEFS["summary"],
                "properties": {**_DEFS["summary"]["properties"], **_VERIFY_TOTALS},
                "required": [*_DEFS["summary"]["required"], *_VERIFY_TOTALS],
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
                    "dependencies": {"enum": ["custom", "default", "none"]},
                    "notes": {"type": "array", "items": {"type": "string"}},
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
            "source": {"enum": ["core", "fallback"]},
            "note": {"type": "string"},
            "constructs": {
                "type": "array",
                "items": _obj(
                    {
                        "id": {"type": "string"},
                        "description": {"type": "string"},
                        "status": {
                            "type": "string",
                            "description": "As reported by the core; `unknown` when it reports none.",
                        },
                        "phase": {"type": "string"},
                        "note": {"type": "string"},
                    }
                ),
            },
        },
    ),
    "verify": _head(
        "verify",
        {
            "ok": {"type": "boolean"},
            "level": {"enum": ["parse", "fmt", "check", "clippy", "test"]},
            "rungs": {"type": "array", "items": {"type": "string"}},
            "tools": {
                "type": "object",
                "properties": {
                    "rustfmt": {"type": "boolean"},
                    "cargo": {"type": "boolean"},
                    "clippy": {"type": ["boolean", "null"]},
                },
            },
            "summary": {
                **_DEFS["summary"],
                "properties": {
                    **_DEFS["summary"]["properties"],
                    **_VERIFY_TOTALS,
                    "functions_with_rust": _INT,
                    "failing_functions": _INT,
                    "highest_rung_counts": {"type": "object", "additionalProperties": _INT},
                },
                "required": [
                    *_DEFS["summary"]["required"],
                    *_VERIFY_TOTALS,
                    "functions_with_rust",
                    "failing_functions",
                    "highest_rung_counts",
                ],
            },
            "files": {
                "type": "array",
                "items": _obj(
                    {
                        "file": {"type": "string"},
                        "translation_status": {"type": "string"},
                        "rungs": {
                            "type": "object",
                            "additionalProperties": {"$ref": "#/$defs/rung"},
                        },
                        "functions": {
                            "type": "array",
                            "items": {"$ref": "#/$defs/function_verdict"},
                        },
                    }
                ),
            },
        },
    ),
    "apply": _head(
        "apply",
        {
            "ok": {"type": "boolean"},
            "todo_id": {"type": "string"},
            "status": {"enum": ["accepted", "rejected", "failed", "unverified"]},
            "file": _STR_OR_NULL,
            "function": _STR_OR_NULL,
            "gate": _obj(
                {
                    "passed": {"type": ["boolean", "null"]},
                    "violations": {
                        "type": "array",
                        "items": _obj(
                            {
                                "token": {"type": "string"},
                                "line": _INT,
                                "message": {"type": "string"},
                            }
                        ),
                    },
                    "allowed": {"type": "array", "items": {"type": "string"}},
                }
            ),
            "verification": {
                "oneOf": [
                    {"type": "null"},
                    _obj(
                        {
                            "level": {"const": "check"},
                            "rungs": {"type": "object"},
                            "fmt_advisory": {"type": ["string", "null"]},
                            "errors": {"type": "array", "items": {"type": "string"}},
                            "tools": {"type": "object"},
                        }
                    ),
                ]
            },
            "patch_path": _STR_OR_NULL,
            "reason": _STR_OR_NULL,
        },
    ),
    "eval": _head(
        "eval",
        {
            "ok": {"type": "boolean"},
            "level": {"type": "string"},
            "corpus": {"type": "string"},
            "metrics": {
                "type": "object",
                "properties": {
                    "files": _INT,
                    "python_lines": _INT,
                    "functions_total": _INT,
                    "functions_translated": _INT,
                    "functions_check_clean": _NULL_INT,
                    "functions_check_clean_pct": {"type": ["number", "null"]},
                    "files_fully_clean": _NULL_INT,
                    "files_with_parsing_rust": _INT,
                    "todos_open": _INT,
                    "todos_per_100_lines": {"type": "number"},
                    "todos_per_100_lines_by_code": {
                        "type": "object",
                        "additionalProperties": {"type": "number"},
                    },
                    "todos_per_100_lines_by_kind": {
                        "type": "object",
                        "additionalProperties": {"type": "number"},
                    },
                    "needs_review": _INT,
                },
                "required": [
                    "files",
                    "python_lines",
                    "functions_total",
                    "functions_translated",
                    "functions_check_clean",
                    "functions_check_clean_pct",
                    "files_fully_clean",
                    "todos_open",
                    "todos_per_100_lines",
                    "todos_per_100_lines_by_code",
                ],
            },
            "expectations_failed": {"type": "array", "items": {"type": "string"}},
            "baseline": {"type": ["object", "null"]},
            "files": {"type": "array", "items": {"type": "object"}},
            "markdown": {"type": "string"},
        },
    ),
    "contract": _head(
        "contract",
        {
            "ok": {"type": "boolean"},
            "python": {"$ref": "#/$defs/contract_side"},
            "rust": {"$ref": "#/$defs/contract_side"},
            "normalisation": {"type": "array", "items": {"type": "string"}},
            "summary": _obj(
                {
                    "findings": _INT,
                    "errors": _INT,
                    "warnings": _INT,
                    "operations_compared": _INT,
                    "operations_identical": _INT,
                    "by_code": {"type": "object", "additionalProperties": _INT},
                }
            ),
            "findings": {"type": "array", "items": {"$ref": "#/$defs/contract_finding"}},
            "markdown": {"type": "string"},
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
                            "kind": {
                                "enum": ["usage", "internal", "missing_dependency", "missing_core"]
                            },
                            "message": {"type": "string"},
                        }
                    ),
                    "additionalProperties": True,
                },
            }
        ),
    },
}
