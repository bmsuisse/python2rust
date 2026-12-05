---
name: python2rust
description: Translate typed Python to Rust with the python2rust CLI and finish the parts it could not translate. Use when asked to port, migrate or rewrite Python modules (typed, Python 3.14 syntax) to Rust, to measure how much of a Python codebase can be translated mechanically, or to fix the todo!() placeholders in Rust that python2rust generated.
---

# python2rust

python2rust turns **typed Python** into Rust mechanically and **never silently**. Whatever it cannot
translate becomes a loud `todo!()` plus a machine-readable diagnostic. Your job is to close those
TODOs, verify with the compiler, and escalate what needs review. It is alpha software: expect TODOs.

Run it without installing: `uvx python2rust ...` (or `python2rust ...` / `py2rust ...` once installed).
Every command takes `--json`: stdout is then exactly one JSON document, human text goes to stderr.
Nothing is interactive. `-` reads stdin.

## Exit codes (all commands)

| code | meaning |
|---|---|
| 0 | ok: no TODOs, no error diagnostics, (check: it compiles) |
| 1 | ran fine, but there are TODOs / error diagnostics / compile errors |
| 2 | usage error: bad flag, missing path, invalid config (`--json` gives an error document) |
| 3 | internal error or missing optional dependency (a bug in python2rust, or `mcp` extra missing) |

Error document (exit 2 and 3, with `--json`): `{"schema_version": 1, "ok": false, "error": {"kind": "usage|internal|missing_dependency", "message": "..."}}`.

## The loop

1. **Translate**: `python2rust translate src/ -o rust_out/ --json [--config project.toml]`
   Writes `<name>.rs`, `<name>.todo.json` and `<name>.diagnostics.json` per Python file.
2. **Read the TODOs**: `python2rust todos src/ -o rust_out/ --json` (the hand-off contract below).
3. **Fix one TODO at a time**: open the Rust file at `rust_line`, replace only the `todo!()` span
   using `python_snippet` and `rust_context`. Keep signatures and everything else unchanged.
4. **Check**: `python2rust check rust_out/ --json [--deps-from Cargo.toml] [--offline]`
   Compiles the Rust in a throwaway crate and groups errors by category with the Python line.
5. **Iterate** until `check` exits 0 and `todos` lists nothing you have not handled. If an edit
   makes the error count rise, revert it and try another approach.
6. **Escalate** every TODO with `needs_review: true` (and any translated function a diagnostic flags
   with a review code) to a human or a stronger model. Do not call those finished.

Never edit generated Rust blindly (without the matching Python snippet), never delete a `todo!()`
without replacing it by real code, never mark work done while `check` fails or TODOs remain.

## JSON contracts (full JSON Schemas: `python2rust schema [NAME]`)

`translate --json` (schema `translate`):
```json
{"schema_version": 1, "command": "translate", "version": "0.1.0", "ok": false,
 "summary": {"files": 1, "files_clean": 0, "files_with_todos": 1, "files_failed": 0,
             "functions_total": 2, "functions_clean": 1, "models_total": 1, "models_clean": 1,
             "todo_count": 1, "needs_review_count": 0, "error_count": 0, "warning_count": 1,
             "drift_count": 1, "drift_by_code": {"PY2RS041": 1}},
 "files": [{"file": "shop.py", "status": "todo", "rust_path": "out/shop.rs", "rust": null,
            "stats": {"functions_total": 2, "functions_clean": 1, "models_total": 1, "models_clean": 1, "todo_count": 1},
            "diagnostics": [{"code": "PY2RS019", "severity": "warning", "message": "...", "file": "shop.py",
                             "line": 15, "col": 11, "construct": "call to unknown function getattr()", "hint": null}],
            "todos": [], "patches": [], "notes": [], "error": null,
            "drift": [{"code": "PY2RS041", "file": "shop.py", "line": 9,
                       "message": "Drift: int is i64 while Python ints are unbounded; ...",
                       "construct": "i64 arithmetic"}]}]}
```
`drift` is the drift ledger: places where the Rust compiles but may behave differently from the
Python (PY2RS041..PY2RS049: overflow, float formatting, strict deserialisation, panics instead of
exceptions, ...). A clean, compiling file can still have drift notes: read them before trusting it.
`status` is `clean | todo | error | internal_error`. Without `-o`, `rust` holds the source inline and
`rust_path` is null. Diagnostic codes are `PY2RS<NNN>`; `python2rust explain PY2RS019` says what a code
means, why, the typical fix and a before/after example.

`todos --json` (schema `todos`): `{"count": N, "todos": [...], "failed_files": [...]}`; each todo, the unit of work for one agent:
```json
{"id": "teb7ba511", "code": "PY2RS019", "file": "shop.py", "line": 15, "kind": "stmt",
 "python_snippet": "getattr(o, name)",
 "rust_context": "pub fn get(o: Item, name: String) -> String {\n    todo!(\"python2rust teb7ba511 PY2RS019: call to unknown function getattr() at shop.py:15\");\n}", "rust_line": 18,
 "needs_review": false, "review_reason": null,
 "rust_file": "out/shop.rs", "hint": "translate by hand from the python snippet",
 "instruction": "Fix teb7ba511 (stmt, PY2RS019): write Rust that does what the Python at shop.py:15 does, to replace the todo!() at out/shop.rs:18. Do not edit the generated file. Submit only the replacement for that todo!() with `python2rust apply teb7ba511 --patch FILE` ... keep signatures; take types and helper names from rust_context."}
```
`instruction` is the exact task text: follow it literally. `--jsonl` prints one such object per line.

`check --json` (schema `check`): `cargo.status` is `ok | errors | skipped | failed`:
```json
{"ok": false, "translation": {"summary": {}, "files": []},
 "cargo": {"available": true, "status": "errors", "reason": null, "errors": 1, "warnings": 0,
           "errors_by_category": {"type-mismatch": 1},
           "diagnostics": [{"file": "shop.py", "rust_file": "src/m000.rs", "rust_line": 8, "rust_col": 5,
                            "code": "E0308", "category": "type-mismatch", "message": "mismatched types",
                            "python_line": 15, "mapped_by": "source_map", "todo_id": "teb7ba511"}]}}
```
`skipped` means cargo is not installed: the code was NOT compiled; say so, do not report success.
`failed` means cargo itself failed (offline cache, bad `--deps-from`); read `reason`. Categories:
type-mismatch, trait-bound, no-such-method, unresolved-name/-type/-import, use-after-move, borrow,
mutability, type-annotations-needed, lifetime, wrong-arg-count, no-such-field, async, syntax, other.
Crate imports show as `unresolved-import` unless you pass `--deps-from Cargo.toml`.

Other commands: `coverage PATH... --json` (corpus metrics, plus a markdown table), `constructs`
(the core's own list: supported / partial / todo constructs with their PY2RS codes), `doctor --json` (python, core, rustfmt, cargo,
config), `schema`, `skill`, `mcp` (stdio MCP server, needs `python2rust[mcp]`).

## Configuration

`--config project.toml` carries project knowledge the translator cannot guess: `import_map` (Python
module to Rust path), `library_map` (third-party call to crate API), `type_map`, `review_patterns`
(what must be flagged for review). An unmapped import is a diagnostic (`PY2RS004`): fix it in the
config and re-translate rather than patching every file.

## Worked example

```text
$ cat shop.py
from dataclasses import dataclass


@dataclass
class Item:
    id: int
    title: str


def add(a: int, b: int) -> int:
    return a + b


def get(o: Item, name: str) -> str:
    return getattr(o, name)

$ python2rust todos shop.py -o out --json --quiet    # exit 1: one todo, teb7ba511 = function `get`
$ cat -n out/shop.rs                                  # line 18 is the todo!() named by rust_line
    17  pub fn get(o: Item, name: String) -> String {
    18      todo!("python2rust teb7ba511 PY2RS019: call to unknown function getattr() at shop.py:15");
    19  }
```
Read `python_snippet` (`getattr` with a computed name): no static Rust form, so decide with the
caller which attributes are valid and write a `match`:
```rust
pub fn get(o: &Item, name: &str) -> Result<String, Error> {
    match name {
        "id" => Ok(o.id.to_string()),
        "title" => Ok(o.title.clone()),
        _ => Err(Error::UnknownField(name.to_string())),
    }
}
```
Then `python2rust check out/ --deps-from Cargo.toml --json`: exit 0 and `cargo.status == "ok"` means it
compiles; a remaining `needs_review` flag still needs a reviewer. Behavioural equivalence is **not**
proven by any of this: add tests on both sides for anything that matters.

## MCP

`python2rust mcp` serves the same operations over stdio: `translate_source`, `list_todos`,
`explain_diagnostic`, `check_rust`, `coverage`. Each returns the JSON documents above. Paths the tools
read (config, coverage) are limited to `--root` (default: the working directory).
