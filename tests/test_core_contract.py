"""The CLI's JSON schemas must describe exactly what the real core produces.

These tests fail when the core adds, renames or drops a field of Diagnostic, Todo, TranslateResult,
the source map, the drift ledger or CONSTRUCTS without the CLI's schemas following.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import jsonschema

from python2rust.cli import ops
from python2rust.cli.inputs import Source
from python2rust.core import (
    CONSTRUCTS,
    DIAGNOSTIC_CODES,
    Construct,
    Diagnostic,
    DriftEntry,
    Todo,
    TranslateResult,
)
from python2rust.core.emit import SourceMapEntry
from python2rust.report.schemas import SCHEMAS

DEFS = SCHEMAS["translate"]["$defs"]
DATA = Path(__file__).parent / "data"
# what the CLI adds around a core record (agent hand-off, state of the patch overlay)
TODO_EXTRAS = {"rust_file", "hint", "instruction", "state"}
# per-file fields that belong to the CLI, not to TranslateResult
FILE_EXTRAS = {"file", "status", "rust_path", "patches", "notes", "error", "module"}


def props(name: str) -> set[str]:
    return set(DEFS[name]["properties"])


def test_diagnostic_fields_match_the_schema():
    assert {f.name for f in dataclasses.fields(Diagnostic)} == props("diagnostic")
    assert set(DEFS["diagnostic"]["required"]) == props("diagnostic")


def test_todo_fields_match_the_schema():
    assert {f.name for f in dataclasses.fields(Todo)} | TODO_EXTRAS == props("todo")


def test_translate_result_fields_match_the_file_result_schema():
    result = {f.name for f in dataclasses.fields(TranslateResult)}
    # `schemas` feeds render_api_docs only; `source_map` is a sidecar (.rs.map), not in the JSON
    assert result - {"schemas", "source_map"} | FILE_EXTRAS == props("file_result")


def test_source_map_and_drift_entries_match_the_schema():
    assert set(SourceMapEntry.__annotations__) == props("source_map_entry")
    assert set(DriftEntry.__annotations__) == props("drift_entry")


def test_construct_rows_match_the_schema():
    row = SCHEMAS["constructs"]["properties"]["constructs"]["items"]
    assert set(Construct.__annotations__) == set(row["properties"])
    assert {c["status"] for c in CONSTRUCTS} <= set(row["properties"]["status"]["enum"])


def test_every_core_code_fits_the_schema_patterns():
    pattern = DEFS["diagnostic"]["properties"]["code"]["pattern"]
    validator = jsonschema.Draft202012Validator({"type": "string", "pattern": pattern})
    assert all(validator.is_valid(code) for code in DIAGNOSTIC_CODES)


def _all_data_files() -> list[Path]:
    return [p for p in sorted(DATA.glob("*.py")) if not p.stem.startswith("hostile_huge")]


def test_real_core_output_validates_against_the_published_schemas():
    """Every golden input, translated by the real core through the CLI's own operations."""
    from python2rust.core import Config

    sources = [
        Source(p.name, p.name, p.read_text(encoding="utf-8"), None) for p in _all_data_files()
    ]
    config = Config(format=False, schema="utoipa")
    entries = [ops.translate_one(s, config) for s in sources]
    assert any(e["drift"] for e in entries) and any(e["todos"] for e in entries)
    doc, _ = ops.translate_doc(entries)
    jsonschema.validate(doc, SCHEMAS["translate"])
    for e in entries:  # the sidecar document too
        for row in e["source_map"] or ():
            jsonschema.validate(row, {"$ref": "#/$defs/source_map_entry", "$defs": DEFS})
    cov, _ = ops.coverage_doc(entries)
    jsonschema.validate(cov, SCHEMAS["coverage"])


def test_a_core_failure_result_still_validates():
    """Syntax errors and limits come back as a TranslateResult with one error diagnostic."""
    from python2rust.core import translate_source

    r = translate_source("def f(:\n", "bad.py")
    assert r.diagnostics[0].severity == "error"
    entry = ops.translate_one(Source("bad.py", "bad.py", "def f(:\n", None), None)
    doc, _ = ops.translate_doc([entry])
    jsonschema.validate(doc, SCHEMAS["translate"])
