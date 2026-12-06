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

## Start here: port a whole project

Run this flow from the project root; every command takes `--json`, nothing is interactive, and
`python2rust status --json` always names the phase and the exact next command (run it whenever unsure).

1. `python2rust init --questions --json`: the interview. Each question has `id`, `question`,
   `why_it_matters`, `kind` (`choice | multi | list | int | text`), `options` (`value`, `label`,
   `consequence`), `default`, `ask_human` and `only_if`.
2. **Ask the human ALL questions in ONE message**, showing each question, its options with their
   consequences, and the default. Skip a question whose `only_if` does not hold. Questions with
   `ask_human: true` need the human's decision; for the rest show the default and let them override it.
3. `python2rust init --answers answers.json` (`{"id": value}`; lists for `multi`/`list`) or repeated
   `--answer id=value`. Unknown ids and bad values are exit 2 naming the allowed values. Writes
   `python2rust.toml` and `.python2rust/state.json`; re-running needs `--force`.
4. `python2rust plan --json`: units in dependency order (import cycles are one unit, leaves first, easy
   first) with size, async and exception facts, tests found, a mechanical coverage estimate, risk flags and
   a difficulty score. Static analysis only: your code is never run. Writes `.python2rust/plan.json`.
5. Loop until `status` says `complete`:
   - `python2rust next --json`: one unit as a brief (`unit`, `decisions`, `mapping_notes`,
     `open_questions`, `commands`, `acceptance`, `markdown`); it also refreshes `PORTING.md`.
   - Port the unit with the commands in the brief (`port`, `todos`, `apply`, `verify`). They work on the
     whole planned project and narrow to the unit with `--unit UNIT`: imports between units resolve and the
     crate keeps every unit.
   - `python2rust done UNIT --json`: records the unit only if the rungs of the chosen output tier pass
     (`draft` compiles; `verified` adds equivalence, which needs `done UNIT --run-python` once the human
     answered `run_python: yes`; `production` adds clippy and tests). The recorded `tier` is what ran
     (`compiled`, `tested`, `verified`, `production`). Exit 1 lists what is `missing`; `not_verified` says
     what could not be checked, with the command to run.
6. Report units done, what `done` could not verify, and `review_queue` from `status`.

`status --json`: `{"phase": "init needed|plan needed|porting|verifying|complete", "current_unit": ...,
"blockers": [...], "next_command": "...", "open_questions": [...], "review_queue": {"todos": [...],
"units": [...]}, "progress": {...}}`.

Rules: never answer an `ask_human` question for the human; use `--defaults` only when they told you to;
never pass `--force` or `--reviewed` yourself; never use `--run-python` unless they answered
`run_python: yes` (it executes their code); never claim a unit is done while `done` exits 1.

## Exit codes (all commands)

| code | meaning |
|---|---|
| 0 | ok: no TODOs, no error diagnostics, (check: it compiles) |
| 1 | ran fine, but TODOs / error diagnostics remain, or the result could not be verified (no cargo) |
| 2 | usage error: bad flag, missing path, invalid config (`--json` gives an error document) |
| 3 | internal error, missing core or missing optional dependency (a bug, or `mcp` extra missing) |
| 4 | the Rust does not compile or verify: compile errors, a failing clippy/test/equiv rung, a fix rejected by `apply` |

Error document (exit 2 and 3, with `--json`): `{"schema_version": 1, "ok": false, "error": {"kind": "usage|internal|missing_dependency|missing_core|rust_openapi", "message": "..."}}`.

## The loop

1. **Translate**: `python2rust translate src/ -o rust_out/ --json [--config project.toml]`
   Writes `<name>.rs`, `<name>.todo.json` and `<name>.diagnostics.json` per Python file.
2. **Read the TODOs**: `python2rust todos src/ -o rust_out/ --json` (the hand-off contract below).
3. **Fix one TODO at a time**: write the replacement for the `todo!()` using `python_snippet` and
   `rust_context` (keep signatures) and submit it: `python2rust apply TODO_ID --patch fix.rs --json`
   (`-` for stdin). The fix is stored in `.python2rust/patches/` and re-applied by every translate; never edit the
   generated file. `apply` rejects `todo!`, `unimplemented!`, `unreachable!`, `unwrap`/`expect`, `panic!`,
   `loop {}`, `#[allow]`, `Default::default()` stand-ins, `process::exit`, `unsafe`, `transmute`, `include*!`,
   `env!` and build-script tricks (exit 1, JSON reason), and accepts a fix only if the function compiles
   every translated `#[test]` that uses the module passes (tests that reach another open TODO are listed as
   `skipped-todo`; a TODO inside a test is refused; `unverified`, not accepted, when cargo is missing or the tests
   cannot run; exit 4 on compile errors or a failing test) and, for a pure function with a JSON-able signature,
   the output equals the Python's: that needs `--run-python` (it executes the Python in a child process with best-effort limits, not an OS sandbox; only with the
   human's yes), otherwise the fix is `unverified`. `--no-equiv` accepts at check+tests and records it
   (`verified_level`: "check+tests, not equivalence"). `cfg!`/`#[cfg]` are rejected. Never edit or delete a test
   to make the Rust pass.
4. **Check**: `python2rust check rust_out/ --json [--deps-from Cargo.toml] [--offline]`
   Compiles the Rust in a throwaway crate and groups errors by category with the Python line.
5. **Iterate** until `check` exits 0 and `todos` lists nothing you have not handled. If an edit
   makes the error count rise, revert it and try another approach.
6. **Escalate** every TODO with `needs_review: true` (and any translated function a diagnostic flags
   with a review code) to a human or a stronger model. Do not call those finished.

Never edit generated Rust, never delete a `todo!()` without replacing it by real code through `apply`, never
mark work done while `check` fails or TODOs remain.

`python2rust port SRC -o CRATE` runs the whole loop (translate, one `cargo check` per round, repair per function:
stored fix, compiler suggestions, then a model) and prints a JSON round log. `--agent none` (default) is a dry run
that lists the tasks it would send; nothing leaves the machine without `--agent cmd|anthropic|openai|azure`
(`cmd` gets task JSON on stdin, see `python2rust schema port-task`, and prints patch JSON, see `port-patch`).
The report's `unverified_patches` lists each model fix with its `id`, `file`, `function` and `patch_path`.
Submit each fix with `apply` to run the acceptance checks before calling `done`.
`python2rust go SRC -o CRATE --parity technical --cleanup` runs the full token-efficient 4-stage hybrid loop:
(0) 0-token mechanical transpile + rustc autofix, (1) function-scoped compile/TODO repair with persisted `rules`
injected, (2) behavioral parity repair (`--run-python` and/or `--replay-dir`, under `--parity bytewise` or
`technical`), and (3) parity-gated BeautifulRust/Axum AI cleanup (`--cleanup`, touching only flagged functions and
rolling back any edit that breaks parity). Reports exact mechanical-vs-AI leverage and tokens per stage.

`python2rust record --kind http|cli ... -o cases/` records black-box ground truth from the reference Python app
(running each case 2× by default to auto-detect nondeterministic JSON paths/lines). `python2rust replay cases/
--parity bytewise|technical` replays against Rust (with `--case NAME` for a fast single-case loop, compact paged
diffs, optional `--side-effect-cmd`, and deterministic `--report-out replay-report.md`).

`python2rust rules add|list|rm` stores persistent human corrections in `.python2rust/rules.json` (injected into every
agent prompt and unit brief). `python2rust obligations check|list|waive|attest` enforces the unified cutover gate
(OpenAPI routes + replay coverage + `layers` + `fallbacks` + `review`); `waive` and `attest` are CLI-only human
decisions and have no MCP tool.

`python2rust contract PYTHON_OPENAPI.json RUST_CRATE_OR_OPENAPI.json` (experimental) diffs a FastAPI port's
OpenAPI document against the Python one (stable `PY2RS-C###` codes, exit 0 identical / 1 differences).

## JSON contracts (full JSON Schemas: `python2rust schema [NAME]`)

`translate --json` (schema `translate`):
```json
{"schema_version": 1, "command": "translate", "version": "0.1.0", "ok": false,
 "summary": {"files": 1, "files_clean": 0, "files_with_todos": 1, "files_not_clean": 0, "files_failed": 0,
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
`status` is `clean | not_clean | todo | error | internal_error`. A file with unresolved behavior
findings and no open TODOs reports `not_clean` and exits 1. Without `-o`, `rust` holds the source inline and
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
(the core's own list: supported / partial / todo constructs with their PY2RS codes), `review PATH... --json`
(BeautifulRust + FastAPI/Axum static idiom reviewer, plus `--lint-ratchet CARGO_DIR`),
`explain-lint LINT --json` (application vs library lint guidance),
`layers DIR --baseline FILE --json` (R1/R2/R4 Axum layering ratchet),
`fallbacks DIR --max 0 --json` (strangler-fig Python hand-back ratchet),
`scaffold fastapi -o DIR --name NAME [--front-door] --json` (clean layered Axum + Utoipa workspace; `--front-door` adds a strangler-fig HTTP fallback proxy to `UPSTREAM_PYTHON_URL` with `PYTHON_FALLBACK_LOG` and per-route env toggles),
`go SRC -o CRATE --parity bytewise|technical [--cleanup] --json` (4-stage token-efficient hybrid transpile → parity → cleanup loop),
`record` / `replay` (black-box HTTP & CLI ground-truth recording with 2× nondeterminism detection and bytewise/technical replay),
`rules add|list|rm` (persistent human rules injected into prompts and briefs),
`obligations check|list|waive|attest` (unified cutover ledger; waive/attest are human-only CLI commands),
`contract PY_OPENAPI.json [RS_OPENAPI_OR_CRATE] --json` (`--generate-inventory-test OUT.rs` / `--probe-url URL` for auth-before-422),
`doctor --json` (python, core, rustfmt, cargo, config), `schema`, `skill`, `mcp` (stdio MCP server, needs `python2rust[mcp]`).

## Idiomatic Rust & BeautifulRust Guidance

Adapted from [BeautifulRust](https://www.beautifulrust.dev/) (MIT), with explicit overrides for application / FastAPI services:

- **Keep the port proportionate**: port observable behavior into idiomatic Rust (`Result`, enums, `Option`, `IndexMap` only where order matters). Keep `rt::Shared` / `Rc` / `RefCell` internal — never leak them into `pub fn` or `pub struct` APIs.
- **Application vs. Library profiles** (`--profile application` vs `library`):
  - **Application / FastAPI services**: `unsafe_code = "forbid"`, typed `thiserror` enums mapped to `ApiError` (not `anyhow`), no speculative builders/newtypes/traits without a second caller, `elided_lifetimes_in_paths = "allow"` (required by `utoipa::path`), skip library-only doc/exhaustive lints, and promote deferred restriction lints (`unwrap_used`, `as_conversions`, `clone_on_ref_ptr`) monotonically via `review --lint-ratchet`.
  - **Published libraries**: strict BeautifulRust (`pedantic`, `missing_docs`, `exhaustive_enums`, `unreachable_pub`, `max-fn-params-bools = 0`).
- **Suppressions**: never put `#![deny(warnings)]` in source (enforce `-D warnings` in CI). Never add bare `#[allow(...)]` — fix the lint or use `#[expect(lint, reason = "...")]` on the narrowest item.
- **Async hazards**: never hold a `std::sync::MutexGuard` / `RwLock*Guard` across `.await`; never call `std::fs` or `std::thread::sleep` directly in `async fn` (use `tokio::fs` or `spawn_blocking`, moving semaphore permits inside the closure).

## FastAPI Backend → Axum + Utoipa Checklist

1. **Scaffold cleanly from day one**: `python2rust scaffold fastapi -o rust/ --name myservice` creates `routes/` (pure tables), `handlers/`, `services/`, `models/`, `state.rs` (nested `FromRef` sub-states), `settings.rs` (`from_lookup`, never mutating process env in tests), `api_error.rs` (`ApiError` + `Check`), and `--print-openapi` for `env -i` OpenAPI drift checks.
2. **Auth before 422**: FastAPI runs `Depends(auth)` before body/query parsing; Axum runs extractors in parameter order. Always put auth/caller extractors (or route-group middleware) **before** `Query`/`Path`/`Json`/`Multipart` extractors. Verify with `python2rust review` and `python2rust contract PY.json --probe-url http://127.0.0.1:PORT`.
3. **One `routes!()` per distinct path**: combining two different paths in one `utoipa_axum::routes!(a, b)` compiles cleanly and **panics at router startup**. Only share one `routes!()` for different HTTP methods on the *same* path. Note also that Axum auto-registers `HEAD` on `GET` handlers.
4. **Prevent sprawl with monotonic ratchets**: run `python2rust layers crates/ --baseline layers-ratchet.json` (R1 no HTTP in domain, R2 no DB in HTTP, R4 pure route tables) and `python2rust fallbacks crates/ --max 0` at cutover.
5. **Live route inventory**: run `python2rust contract openapi-py.json --generate-inventory-test tests/route_inventory.rs` to probe every FastAPI endpoint through the real `Router` in `cargo test`.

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
`explain_diagnostic`, `explain_lint`, `review_rust`, `check_layers`, `list_rules`, `replay_cases`,
`check_obligations`, `check_rust`, `coverage`, `apply_patch`,
and the workflow tools `init_questions`, `init_apply`,
`plan`, `next_unit`, `mark_done` (needs `--allow-compile`; never runs your Python) and `status`. Each returns the JSON documents above. Paths the tools
read (config, coverage) are limited to `--root` (default: the working directory). The tools that run cargo
(`check_rust`, `apply_patch`, coverage levels check and above) need `--allow-compile`: cargo executes code and
they compile model-supplied Rust, so enable it only with the human's agreement.
