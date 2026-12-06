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
    "drift_entry": _obj(
        {
            "code": {"type": "string", "pattern": "^PY2RS[0-9]{3}$"},
            "file": {"type": "string"},
            "line": _INT,
            "message": {"type": "string"},
            "construct": _STR_OR_NULL,
        }
    ),
    "source_map_entry": _obj(
        {
            "rust_line": _INT,
            "py_file": {"type": "string"},
            "py_line": _INT,
            "py_end_line": _INT,
            "item": {"type": "string"},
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
            "status": {"enum": ["clean", "not_clean", "todo", "error", "internal_error"]},
            "rust_path": _STR_OR_NULL,
            "rust": {**_STR_OR_NULL, "description": "Inline Rust, present unless -o wrote it."},
            "stats": {"$ref": "#/$defs/stats"},
            "diagnostics": {"type": "array", "items": {"$ref": "#/$defs/diagnostic"}},
            "todos": {"type": "array", "items": {"$ref": "#/$defs/todo"}},
            "patches": {"type": "array", "items": {"$ref": "#/$defs/patch_report"}},
            "drift": {
                "type": "array",
                "items": {"$ref": "#/$defs/drift_entry"},
                "description": "Drift ledger: where the Rust may behave differently from the Python.",
            },
            "notes": {"type": "array", "items": {"type": "string"}},
            "required_crates": {
                "type": "object",
                "description": "Crates (version, features) the generated Rust uses.",
                "additionalProperties": _obj(
                    {
                        "version": {"type": "string"},
                        "features": {"type": "array", "items": {"type": "string"}},
                    }
                ),
            },
            "required_features": {"type": "array", "items": {"type": "string"}},
            "not_clean": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Rust items the core counts not clean: a TODO, drift or unenforced behaviour, also transitively.",
            },
            "tests": {
                "type": "array",
                "description": "Python tests found and translated (or dropped, with the reason).",
                "items": _obj(
                    {
                        "py_id": {"type": "string"},
                        "py_file": {"type": "string"},
                        "py_line": _INT,
                        "rust_name": {"type": "string"},
                        "status": {"enum": ["translated", "partial", "dropped"]},
                        "reason": _STR_OR_NULL,
                        "label": _STR_OR_NULL,
                    }
                ),
            },
            "error": _STR_OR_NULL,
        }
    ),
    "patch_report": _obj(
        {
            "todo_id": {"type": "string"},
            "status": {
                "enum": [
                    "applied",
                    "failed",
                    "stale",
                    "orphaned",
                    "not-applied-unverified",
                    "rejected-by-gate",
                    "tampered",
                ]
            },
            "detail": _STR_OR_NULL,
        }
    ),
    "summary": _obj(
        {
            "files": _INT,
            "files_clean": _INT,
            "files_with_todos": _INT,
            "files_not_clean": _INT,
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
            "drift_count": {**_INT, "description": "Entries in the drift ledger."},
            "not_clean_count": {
                **_INT,
                "description": "Items the core counts not clean (see file_result.not_clean).",
            },
            "drift_by_code": {"type": "object", "additionalProperties": _INT},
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
    "port_task": _obj(
        {
            "schema_version": {"const": 1},
            "kind": {"const": "function-body"},
            "task_id": {"type": "string"},
            "tier": {"type": "string"},
            "file": {"type": "string"},
            "function": {"type": "string"},
            "python": _obj(
                {"file": {"type": "string"}, "line": _INT, "snippet": {"type": "string"}}
            ),
            "rust": _obj({"line": _INT, "function": {"type": "string"}}),
            "errors": {
                "type": "array",
                "items": _obj(
                    {
                        "code": _STR_OR_NULL,
                        "message": {"type": "string"},
                        "rust_line": {"type": ["integer", "null"]},
                        "python_line": {"type": ["integer", "null"]},
                    }
                ),
            },
            "open_todos": _INT,
            "signatures": {"type": "array", "items": {"type": "string"}},
            "previous_attempts": {"type": "array", "items": {"type": "object"}},
            "instruction": {"type": "string"},
        }
    ),
    "port_task_full": {
        "type": "object",
        "allOf": [{"$ref": "#/$defs/port_task"}],
        "properties": {"system": {"type": "string"}, "user": {"type": "string"}},
    },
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
                "additionalProperties": {
                    "enum": ["pass", "fail", "skipped", "unverified", "judged"]
                },
            },
            "highest_rung": {"enum": ["parse", "fmt", "check", "clippy", "test", "equiv", None]},
            "check_clean": {
                "type": "boolean",
                "description": "Rust output exists, no todo!() left, and cargo check passes.",
            },
            "messages": {"type": "array", "items": {"type": "string"}},
        }
    ),
}


# Project mode (a directory translated as a whole): where the file sits in the crate. Optional.
_DEFS["file_result"]["properties"]["module"] = {
    "type": "object",
    "description": "Present when the file was translated as part of a project.",
    "properties": {
        "name": {"type": "string", "description": "dotted Python module name"},
        "rust_module": {"type": "string", "description": "e.g. crate::shop::pricing"},
        "crate_path": {"type": "string", "description": "file below the crate's src/"},
        "depends_on": {"type": "array", "items": {"type": "string"}},
        "in_cycle": {"type": "boolean"},
    },
    "required": ["name", "rust_module", "crate_path", "depends_on", "in_cycle"],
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

# one translated Rust test of the `apply` test rung: its Rust path and Python test id (null when
# the translation does not know it), plus `message` (failed) or `why` (skipped-todo)
_APPLY_TESTS = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "test": {"type": "string"},
            "py_id": _STR_OR_NULL,
            "file": _STR_OR_NULL,
            "message": {"type": "string"},
            "why": {"type": "string"},
        },
        "required": ["test", "py_id"],
    },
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
            "level": {"enum": ["parse", "fmt", "check", "clippy", "test", "equiv", None]},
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
            "constructs": {
                "type": "array",
                "items": _obj(
                    {
                        "id": {"type": "string"},
                        "name": {"type": "string"},
                        "status": {
                            "enum": ["supported", "partial", "todo"],
                            "description": "partial: a subset; todo: always an explicit TODO.",
                        },
                        "phase": {"type": "string"},
                        "codes": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "The PY2RS codes this construct can produce.",
                        },
                    }
                ),
            },
        },
    ),
    "verify": _head(
        "verify",
        {
            "ok": {"type": "boolean"},
            "level": {"enum": ["parse", "fmt", "check", "clippy", "test", "equiv"]},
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
                    "warnings": {
                        "type": "array",
                        "items": _obj(
                            {
                                "token": {"type": "string"},
                                "line": _INT,
                                "message": {"type": "string"},
                            }
                        ),
                    },
                },
                ["passed", "violations", "allowed"],
            ),
            "verification": {
                "oneOf": [
                    {"type": "null"},
                    _obj(
                        {
                            "level": {"const": "check"},
                            "rungs": {"type": "object"},
                            "fmt_advisory": {"type": ["string", "null"]},
                            "test_rung": {
                                "enum": ["none", "pass", "fail", "unverified"],
                                "description": "translated #[test]s of the module: none = it has none",
                            },
                            "tests": _obj(
                                {
                                    "scope": {"type": "array", "items": {"type": "string"}},
                                    "passed": _APPLY_TESTS,
                                    "failed": _APPLY_TESTS,
                                    "skipped_todo": _APPLY_TESTS,
                                    "out_of_scope": _INT,
                                },
                            ),
                            "errors": {"type": "array", "items": {"type": "string"}},
                            "tools": {"type": "object"},
                        },
                        # test_rung is absent when `check` already failed: no tests were run
                        ["level", "rungs", "fmt_advisory", "errors", "tools"],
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
    "port": _head(
        "port",
        {
            "ok": {"type": "boolean"},
            "status": {"enum": ["converged", "exhausted", "budget", "no_progress", "dry_run"]},
            "crate": {"type": "string"},
            "agent": _STR_OR_NULL,
            "dry_run": {"type": "boolean"},
            "sends_data": {
                "type": "boolean",
                "description": "True only when an agent backend was chosen.",
            },
            "budget_hit": {"enum": ["iterations", "tokens", "seconds", None]},
            "overlay": {"type": "object"},
            "cache": _obj({"hits": _INT, "misses": _INT}),
            "rounds": {
                "type": "array",
                "items": _obj(
                    {
                        "round": _INT,
                        "errors_before": _INT,
                        "errors_after": _INT,
                        "failing_before": _INT,
                        "failing_after": _INT,
                        "tasks": _INT,
                        "fixed": {"type": "object", "additionalProperties": _INT},
                        "rejected": _INT,
                        "gate_rejected": _INT,
                        "invalid": _INT,
                        "gate_warnings": _INT,
                        "tokens": _INT,
                    }
                ),
            },
            "totals": _obj(
                {
                    "files": _INT,
                    "files_untranslatable": _INT,
                    "functions_failing": _INT,
                    "todos_left": _INT,
                    "compile_errors": _INT,
                    "fixed_by_tier": {"type": "object", "additionalProperties": _INT},
                    "cargo_checks": _INT,
                    "tokens": _INT,
                    "seconds": {"type": "number"},
                }
            ),
            "review_queue": {"type": "array", "items": {"type": "object"}},
            "tasks": {"type": "array", "items": {"$ref": "#/$defs/port_task_full"}},
            "unverified_patches": {
                "type": "array",
                "description": "Model fixes to submit through the apply pipeline.",
                "items": _obj(
                    {key: {"type": "string"} for key in ("id", "file", "function", "patch_path")}
                ),
            },
            "notes": {"type": "array", "items": {"type": "string"}},
        },
    ),
    "port-task": {
        "$schema": _DRAFT,
        "title": "what a `cmd` agent receives on stdin (one JSON object)",
        "$defs": _DEFS,
        **_obj(
            {
                "schema_version": {"const": 1},
                "kind": {"const": "function-body"},
                "task": {"$ref": "#/$defs/port_task"},
                "system": {"type": "string"},
                "user": {"type": "string"},
                "prompt": {
                    "type": "string",
                    "description": "system + user as plain text, for chat CLIs",
                },
            }
        ),
    },
    "port-patch": {
        "$schema": _DRAFT,
        "title": "what a `cmd` agent prints on stdout (one JSON object; a fenced block is tolerated)",
        **_obj(
            {
                "replacement": {
                    "type": "string",
                    "description": "the function BODY: the text between the outer braces",
                },
                "tokens": {"type": "integer"},
                "notes": {"type": "string"},
            },
            ["replacement"],
        ),
    },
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
    "schema": _head(
        "schema",
        {
            "schemas": {"type": "array", "items": {"type": "string"}},
            "exit_codes": {
                "type": "object",
                "description": "The exit code table shared by every command.",
                "additionalProperties": {"type": "string"},
            },
        },
    ),
    "error": {
        "$schema": _DRAFT,
        "title": "python2rust error document (any command, exit 2, 3 or 4)",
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


# --- the equiv rung: fields that only exist from `verify --level equiv` (all optional) ----------

_EQUIV = {
    "enum": ["passed", "passed-judged", "failed", "needs-judgement", "not-applicable"],
    "description": "passed = same output by rules; passed-judged = only a judge says so (never "
    "counted as passed); needs-judgement = presentation-level differences nobody ruled on.",
}
_EQUIV_FIELDS: dict[str, Any] = {
    "equiv": _EQUIV,
    "equiv_reason": _STR_OR_NULL,
    "equiv_inputs": _INT,
    "equiv_counterexample": {
        "type": ["object", "null"],
        "description": "{args, python, rust, diff, shrunk}: the (shrunk) input that differs.",
    },
    "equiv_skipped": {
        "type": "object",
        "additionalProperties": _INT,
        "description": "inputs not compared, by reason (e.g. the Python timed out)",
    },
    "equiv_drift": {
        "type": "array",
        "items": {"type": "object"},
        "description": "ints outside i64 (or inputs Rust cannot take): reported, not silently equal.",
    },
}
_DEFS["function_verdict"]["properties"].update(_EQUIV_FIELDS)
_DEFS["model_verdict"] = {
    "type": "object",
    "properties": {"model": {"type": "string"}, **_EQUIV_FIELDS},
    "required": ["model", "equiv"],
}
_V = SCHEMAS["verify"]["properties"]
_V["files"]["items"]["properties"]["models"] = {
    "type": "array",
    "items": {"$ref": "#/$defs/model_verdict"},
}
_V["summary"]["properties"].update(
    {
        k: _NULL_INT
        for k in (
            "equivalent_by_rules",
            "functionally_equivalent",
            "functions_equiv_applicable",
            "functions_equiv_failed",
            "functions_equiv_needs_judgement",
            "functions_equiv_not_applicable",
            "equiv_drift_findings",
            "models_equiv_passed",
            "models_equiv_total",
        )
    }
)
_V["equiv"] = {"type": "object", "description": "settings and judge accounting of the equiv rung"}
_V["judged"] = {
    "type": "array",
    "items": {"type": "object"},
    "description": "judged passes with the judge's reasons, for human review",
}
_V["spot_check"] = _obj(
    {
        "requested": _INT,
        "sampled": _INT,
        "disagreements": _INT,
        "estimated_false_pass_rate": {"type": ["number", "null"]},
        "reason": _STR_OR_NULL,
    }
)
_A = SCHEMAS["apply"]
_A["properties"]["equiv"] = {
    "type": "object",
    "properties": {
        # not-run: the comparison was needed but not asked for (--run-python); opted-out: --no-equiv
        "status": {"enum": ["not-run", "opted-out", *_EQUIV["enum"]]},
        "decision": {"enum": ["accepted", "failed", "unverified"]},
        "reason": _STR_OR_NULL,
        "needs_review": {"type": "boolean"},
        "judged_accepted_by": {
            "enum": ["accept-judged", "ack-review", None],
            "description": "who vouched for an accepted passed-judged result: accept-judged "
            "(--accept-judged or accept_judged in the TOML), ack-review (needs_review TODO "
            "acknowledged)",
        },
        "accept_judged": {
            "type": "boolean",
            "description": "judged passes were allowed to count (--accept-judged or the TOML key)",
        },
        "inputs": _INT,
        "counterexample": {"type": ["object", "null"]},
        "drift": {"type": "array"},
        "judged": {"type": "array"},
    },
    "required": ["status"],
}
_A["properties"]["verified_level"] = {
    "type": ["string", "null"],
    "description": "what an accepted fix was verified by, e.g. 'check+tests+equivalence' or "
    "'check+tests, not equivalence' (--no-equiv); null when not accepted",
}
_A["required"].append("equiv")

# --- the agent-first workflow: init, plan, next, done, status -------------------------------------
from python2rust.workflow import schemas as workflow_schemas  # noqa: E402

SCHEMAS.update(workflow_schemas.build(_head, _obj))

SCHEMAS.update(
    {
        "review": _head(
            "review",
            {
                "ok": {"type": "boolean"},
                "profile": {"enum": ["application", "library", "none"]},
                "files_scanned": _INT,
                "finding_count": _INT,
                "by_severity": {"type": "object", "additionalProperties": _INT},
                "by_rule": {"type": "object", "additionalProperties": _INT},
                "findings": {
                    "type": "array",
                    "items": _obj(
                        {
                            "rule": {"type": "string"},
                            "severity": {"enum": ["critical", "high", "medium", "low"]},
                            "file": {"type": "string"},
                            "line": _INT,
                            "message": {"type": "string"},
                            "fix": {"type": "string"},
                            "snippet": {"type": "string"},
                        }
                    ),
                },
                "lint_ratchet": {"type": ["object", "null"]},
            },
        ),
        "explain-lint": _head(
            "explain-lint",
            {
                "ok": {"type": "boolean"},
                "lint": {"type": "string"},
                "known": {"type": "boolean"},
                "group": _STR_OR_NULL,
                "profiles": {"type": "object"},
                "summary": {"type": "string"},
                "why": {"type": "string"},
                "fix": {"type": "string"},
                "clippy_docs": _STR_OR_NULL,
            },
        ),
        "layers": _head(
            "layers",
            {
                "ok": {"type": "boolean"},
                "root": {"type": "string"},
                "totals": {"type": "object", "additionalProperties": _INT},
                "total_hits": _INT,
                "counts": {"type": "object"},
                "problems": {"type": "array", "items": {"type": "object"}},
                "updated": {"type": "boolean"},
            },
        ),
        "fallbacks": _head(
            "fallbacks",
            {
                "ok": {"type": "boolean"},
                "root": {"type": "string"},
                "total_sites": _INT,
                "by_file": {"type": "object", "additionalProperties": _INT},
                "problems": {"type": "array", "items": {"type": "object"}},
                "updated": {"type": "boolean"},
            },
        ),
        "scaffold": _head(
            "scaffold",
            {
                "ok": {"type": "boolean"},
                "template": {"type": "string"},
                "out_dir": {"type": "string"},
                "name": {"type": "string"},
                "lint_profile": {"enum": ["application", "library", "none"]},
                "front_door": {"type": "boolean"},
                "files": {"type": "array", "items": {"type": "string"}},
            },
        ),
        "rules": _head(
            "rules",
            {
                "ok": {"type": "boolean"},
                "action": {"enum": ["add", "list", "rm"]},
                "project": {"type": "string"},
                "count": _INT,
                "rules": {
                    "type": "array",
                    "items": _obj(
                        {
                            "id": {"type": "string"},
                            "text": {"type": "string"},
                            "scope": {"type": "string"},
                            "source": {"enum": ["human", "config"]},
                        }
                    ),
                },
            },
        ),
        "record": _head(
            "record",
            {
                "ok": {"type": "boolean"},
                "out_dir": {"type": "string"},
                "cases_file": {"type": "string"},
                "kind": {"enum": ["http", "cli"]},
                "runs": _INT,
                "cases_recorded": _INT,
                "volatile_cases": _INT,
                "case_names": {"type": "array", "items": {"type": "string"}},
            },
        ),
        "replay": _head(
            "replay",
            {
                "ok": {"type": "boolean"},
                "parity": {"enum": ["bytewise", "technical"]},
                "cases_dir": {"type": "string"},
                "totals": _obj(
                    {
                        "total": _INT,
                        "passed": _INT,
                        "failed": _INT,
                        "pass_pct": {"type": "number"},
                    }
                ),
                "routes_passed": {"type": "array", "items": {"type": "string"}},
                "routes_failed": {"type": "array", "items": {"type": "string"}},
                "page": _INT,
                "page_size": _INT,
                "total_pages": _INT,
                "results": {"type": "array", "items": {"type": "object"}},
                "report_path": _STR_OR_NULL,
            },
        ),
        "go": _head(
            "go",
            {
                "ok": {"type": "boolean"},
                "status": {"type": "string"},
                "crate": {"type": "string"},
                "parity": {"enum": ["bytewise", "technical"]},
                "dry_run": {"type": "boolean"},
                "sends_data": {"type": "boolean"},
                "stages": {"type": "object"},
                "leverage": _obj(
                    {
                        "mechanical_lines": _INT,
                        "ai_touched_functions": _INT,
                        "ai_touched_lines": _INT,
                        "mechanical_pct": {"type": "number"},
                        "tokens_by_stage": {"type": "object", "additionalProperties": _INT},
                        "total_tokens": _INT,
                        "seconds": {"type": "number"},
                    }
                ),
                "notes": {"type": "array", "items": {"type": "string"}},
            },
        ),
        "obligations": _head(
            "obligations",
            {
                "ok": {"type": "boolean"},
                "action": {"enum": ["check", "list", "waive", "attest"]},
            },
        ),
    }
)
