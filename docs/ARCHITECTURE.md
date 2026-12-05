# Architecture

python2rust has two halves with a narrow seam between them:

- **the translator core** (`python2rust.core`): Python source in, Rust text plus diagnostics out;
- **the agent surfaces** (this package's CLI, MCP server, schemas, skill): everything that makes the
  output usable by a program or an AI agent.

## Pipeline

```
source ──ast.parse (3.14 grammar)──▶ symbol table (whole corpus) ──▶ typed IR ──▶ Rust emitter ──▶ rustfmt
                                          │                              │             │
                                          └────────── diagnostics (codes PY2RS<NNN>) ◀─┴── todo!() + Todo records
```

1. **Frontend**: the standard library `ast`, so PEP 695, PEP 758, `match` and walrus parse natively.
   No third-party parser, nothing to keep in sync with the language.
2. **Symbol table**: a first pass over all modules collects classes, fields, signatures, constants
   and imports, so the second pass can resolve names and types across files.
3. **Typed IR**: each module is lowered to a small typed intermediate representation. Types, ownership
   decisions and "which exceptions can this raise" are facts on the IR, not string tricks on the AST.
4. **Emitter**: the IR renders to Rust text (which knows precedence and parenthesises), then rustfmt
   owns layout. If rustfmt fails the unformatted text is still written, with a diagnostic.
5. **Library map**: a TOML file (`import_map`, `library_map`, `type_map`, `review_patterns`) maps
   Python modules and calls to Rust paths and flags review areas. Project knowledge lives there, not
   in the translator.
6. **Failure policy**: an unsupported node becomes `todo!("python2rust <ID> PY2RS0xx: ...")` (a real
   expression, with a stable id), plus a `Diagnostic` and a `Todo` record. Output is always written, and a failure never
   produces a silently different program.

## The core contract

The surfaces depend only on this (all imported lazily, so the CLI starts fast). A missing
`python2rust.core` is a hard error (exit 3, JSON error kind `missing_core`): there is no silent
fallback to a placeholder. Tests that need a stand-in install `tests/_stub_core.py`
with `set_core()`; nothing of it is in the package.

```python
# python2rust.core
Diagnostic(code, severity, message, file, line, col, construct, hint)         # frozen dataclass
Todo(id, code, file, line, python_snippet, rust_context, rust_line, kind, needs_review, review_reason)
TranslateResult(rust, diagnostics, todos, stats, source_map, schemas, drift)
translate_source(source, path="<string>", config=None) -> TranslateResult
load_config(path | None) -> Config                 # a dataclass; None gives the defaults; Config.format is the rustfmt switch
DIAGNOSTIC_CODES: dict[str, str]                   # PY2RS<NNN> -> one-line explanation
CONSTRUCTS: list[Construct]                        # {id, name, status, phase, codes}; `constructs` prints it
```

Agreements that the surfaces rely on:

- **Todo ids** are stable content hashes, and every `todo!()` the core emits carries its id in its
  message (`todo!("python2rust <ID> PY2RSnnn: ...")`); item-level TODOs are real `todo!()`
  expressions. `apply` anchors on that id inside comment- and string-free code and treats
  `Todo.rust_line` only as a hint. Nothing found is an error, never a splice into a comment.
- **`source_map`** is a list of `{rust_line, py_file, py_line, py_end_line, item}` sorted by
  `rust_line`; a Rust line belongs to the entry with the largest `rust_line` not above it. Errors,
  `verify` verdicts and the repair loop map rustc spans to Python lines through it, exactly. A module
  without a source map falls back to a heuristic, labelled `approximate`.
- **Config** has the boolean fields `format` (run rustfmt) and `vendor_runtime` (emit the runtime
  helpers instead of depending on the `python2rust-rt` crate). `--no-fmt` and `--vendor-runtime`
  set them with `dataclasses.replace` on the object `load_config` returned; a core whose Config lacks
  a field the user asked for is an error, never a silently ignored flag. There is one formatting
  contract and no signature probing.
- **Semantic drift**: places where the translation is faithful but Rust can behave differently
  (overflow, ordering, repr, floor division, Unicode slicing) are `info` diagnostics with stable
  codes (PY2RS041..PY2RS049, the core's drift ledger `TranslateResult.drift` and `drift.<code>` stats). Reports show them: `drift` per file, `summary.drift_count` and `summary.drift_by_code`, a table in `coverage`.
- **Runtime crate**: the single source is `core/rt_lib.rs` (package data). `check` writes it as a
  crate under the cache dir (once per content hash) and adds it to the scratch crate's dependency
  table; `PYTHON2RUST_RT_PATH` overrides. The repo's `rt/` includes the same file by path.
- **Schemas follow the core**: `tests/test_core_contract.py` fails when `Diagnostic`, `Todo`,
  `TranslateResult`, the source map, `DriftEntry` or `Construct` change without `schemas.py`.
- `[patch_gate]` and `[equivalence]` tables of the project TOML are owned by the CLI; the core's
  `load_config` ignores unknown tables.

## Verification, fixes and the loop

`verify` runs a ladder per function (parse, fmt, check, clippy, test, equiv); `functions_check_clean`
(Rust output, no `todo!()`, passes `cargo check`) is the headline and is never claimed when `check`
could not run. Fixes are never made in generated files: `apply` stores a replacement for one TODO under
`.python2rust/patches/`, behind the anti-cheat gate (tokenised, so spacing and path-call forms do not
hide a `todo!`, `unwrap`, `loop {}` ...) and the ladder; `translate` re-applies stored patches whose
TODO id still exists. `port` automates the whole cycle: `loop.py` is a pure engine with injectable
fixers (stored fix, compiler-suggested edits, a small model, a strong model), `port.py` is the
impure half (crate on disk, one `cargo check` per round, grouping by function). Nothing is sent to a
model unless `--agent` is chosen.

## The package tree

```
python2rust/
  __init__.py  __main__.py  errors.py  _core.py   version, `python -m`, exit codes, lazy access to the core
  core/        the translator: ir/ frontend/ lower/ passes/ emit/ (its own layout, behind the contract above)
  cli/         the command line: main.py (argparse, one handler per command), ops.py (operations
               shared with the MCP server, so both return the same JSON), workflow.py (init, plan, next,
               done, status), inputs.py (files, directories, `-`), doctor.py
  verify/      the validation ladder: check.py (scratch crate, cargo, errors mapped to Python lines),
               ladder.py (rungs and per-function verdicts)
    equiv/     the equivalence rung: __init__.py (orchestration), types, harness (Rust side), runner (the
               only module that runs user Python, a sandboxed child process), procs, compare, judge
  agent/       making Rust compile and correct without hand edits: patches (overlay and anti-cheat
               gate), apply, loop + fixers + port (the repair loop), agents (model backends), review,
               finish, prompts/ (the judge prompt)
  workflow/    the agent-first front door: interview, planner, brief, state, schemas, staticscan
  report/      what the tool says about itself and about a corpus: schemas (JSON Schema of every
               `--json` document), explain, constructs, corpus (eval), contract (OpenAPI diff)
  server/      the MCP server (optional `mcp` extra): mcp_server.py, mcp_workflow.py
  skill/       the agent skill shipped in the wheel, printed by `python2rust skill`
  data/        package data
```

Imports are lazy at the command level (the CLI starts in tens of milliseconds); the package
`__init__.py` files are empty. The MCP package is called `server`, not `mcp`, so it can never be
confused with the SDK it imports.

Design rules: stdout carries data, stderr carries commentary; nothing prompts; ordering is stable
(sorted files, sorted diagnostics); `schema_version` is in every document and bumps on a breaking
change; codes are append-only.

### `check`

Each translated file becomes one module (`m000`, `m001`, ...) of a throwaway crate with its own
`[workspace]`, so it never touches the user's project. `--deps-from Cargo.toml` copies the
`[dependencies]` table (or `[workspace.dependencies]`, resolving `workspace = true` and absolutising
`path`). rustc continues past a broken module, so one run covers a corpus. A rustc error maps to
Python in two ways: inside a `todo!()` span it carries that todo's Python line (`mapped_by: "todo"`);
otherwise it takes the line of the Python def whose Rust item encloses it (`mapped_by: "item"`).
Missing cargo is reported as `status: "skipped"`, never as success.

## What we take from py2many, and what we do differently

[py2many](https://github.com/py2many/py2many) (MIT) was studied for structure; no code is copied.

**Taken, in our own words**
- Many *small, composable transform passes* beat one big translator: py2many runs a sequence of
  rewriters and analysers over the AST (loop-else, destructuring, f-string joins, mutability, ...),
  each doing one thing. Our lowering is organised the same way: one concern per pass.
- A *per-language backend* behind a shared front end: language-independent analysis (scopes, type
  inference) feeds a backend that only knows how to print its language. We keep that split, with Rust as
  the only backend, which lets the Rust emitter be strict about idiom and ownership.
- Run the language's own formatter on the output, and treat formatter failure as a signal.

**Different**
- A *typed IR* instead of annotating and rewriting the Python AST. Types, mutability and raised errors
  are explicit and checkable, and the emitter never has to re-derive them.
- *Never silent.* A construct without a rule is a `todo!()` plus a diagnostic with a stable code. Nothing
  is dropped, approximated or left to a crash.
- *Machine-readable by design.* Diagnostics JSON, per-file `.todo.json` hand-off tasks, JSON Schemas and
  an MCP server, because the consumer is usually an agent.
- *A validation loop.* Output is compiled (`check`) and errors are mapped back to Python lines, so
  progress is a number that can go down, not a feeling.
- *Narrower scope.* Typed Python 3.14 to Rust only, which is what makes the points above affordable.
