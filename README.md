# python2rust

> **Work in progress: not released yet.** The command line, JSON contracts, MCP server, agent docs and CI are in
> place. The translator core (typed IR, models and pure functions, utoipa schemas, source maps) is being built and
> is **not in this snapshot**, so `translate` currently reports that no core is installed (exit code 3) instead of
> producing Rust. Nothing is published to PyPI yet. Follow the branches for progress.

A typed-Python to Rust transpiler built to be used by AI agents.

It translates the **typed subset** of Python (Python 3.14 syntax, annotated functions and models)
into Rust mechanically, and it is **never silent**: whatever it cannot translate becomes a loud
`todo!()` in the output plus a machine-readable diagnostic and a self-contained hand-off task. An
agent (or a person) closes those tasks, a compile check validates the result, and the loop repeats.

## Status and limits

**Alpha. Expect TODOs.** This is early software and it is honest about it.

- Typed Python only. Unannotated code produces placeholders and diagnostics, not guesses.
- Dynamic Python (`getattr` with computed names, `**kwargs` forwarding, `eval`, metaclasses, shared
  mutable state) has no static Rust form: it is a TODO by design, always.
- A translated file that compiles is not a proven-equivalent file. `check` proves the Rust
  type-checks; behaviour needs tests on both sides.
- Which constructs are covered today: `python2rust constructs`. How much of *your* code translates:
  `python2rust coverage src/`. Trust those numbers over this README.

## Built for FastAPI services

python2rust is designed around the shape of a typical **FastAPI + Pydantic** backend, because that is
the codebase it was built to port (a production service of roughly 100k lines, FastAPI to Axum, with
hundreds of routes). The mapping rules (routes, `Depends`, request and response models, `HTTPException`,
routers, uploads, status codes) are derived from that port rather than invented.

What that means today, by version:

| Part of a FastAPI service | 0.1.x | Planned |
|---|---|---|
| Pydantic v2 models, dataclasses, enums, `Literal` -> serde structs and enums with `utoipa` `ToSchema` / `IntoParams` (constraints, descriptions, formats carried over) | translated | validators |
| Pure helper and service functions (typed, synchronous) | translated, `check`-verified | |
| `async def` services, `try`/`except`, `httpx`, database calls | explicit TODOs | 0.2 |
| Routes (`@router.get`, `Depends`, `response_model`) -> Axum handlers + `#[utoipa::path]` | explicit TODOs | 0.2 |
| OpenAPI contract check: `python2rust contract python.json rust.json` diffs your FastAPI `openapi.json` against the Rust one | available | |

Do not expect a FastAPI app to port by running one command. The honest expectation is: models and plain
logic come out mechanically, and the async and route layer is closed task by task by an agent, guided by the
rule table. The status above is updated as route support lands, and `python2rust coverage` reports what your
own code gets.

## Quickstart

```bash
# once published to PyPI (until then: uvx --from git+https://github.com/bmsuisse/python2rust python2rust ...)
uvx python2rust translate shop.py                 # Rust on stdout, summary on stderr
uvx python2rust translate src/ -o rust/           # a directory -> rust/**.rs + .todo.json + .diagnostics.json
uvx python2rust todos src/ -o rust/ --json        # the agent work list
uvx python2rust check rust/ --deps-from Cargo.toml   # cargo check in a scratch crate, errors by category
uvx python2rust explain PY2RS001                  # what a diagnostic means and how to fix it
uvx python2rust coverage src/                     # corpus metrics as a markdown table
```

The console scripts `python2rust` and `py2rust` are the same program. Requires Python >= 3.14;
`rustfmt` and `cargo` are needed only for formatting and `check` (`python2rust doctor` reports what is
available).

## The agent workflow

```
translate  ->  todos  ->  fix each todo!() from its python_snippet + rust_context  ->  check  ->  iterate
```

1. `translate` writes `<name>.rs`, `<name>.todo.json`, `<name>.diagnostics.json` per file.
2. `todos` lists every TODO as a task: Python snippet, surrounding Rust, the exact instruction, and a
   `needs_review` flag for code that a human or stronger model must look at.
3. The agent edits only the `todo!()` span, then runs `check`; errors come back grouped by category
   (type-mismatch, use-after-move, unresolved-import, ...) with the Python line they came from.
4. Stop when `check` exits 0 and nothing flagged for review is unreviewed.

`python2rust skill` prints a ready-to-use agent skill with the exact JSON contracts;
[AGENTS.md](AGENTS.md) holds the rules (never edit generated files blindly, always check, escalate
review items). [docs/AGENT_WORKFLOW.md](docs/AGENT_WORKFLOW.md) is the short version.

### Start a port: a prompt for your agent

Paste this into Claude Code, Codex or any coding agent that can run shell commands. Replace the
three values in angle brackets first.

````text
You are porting a typed Python codebase to Rust with python2rust. Work in small, checked steps.

Setup
- Python source: <path/to/python/src>. Rust target crate: <path/to/rust/crate> (create it with
  `cargo new --lib` if missing; add the dependencies python2rust reports as unresolved).
- Run `uvx python2rust doctor --json` and `uvx python2rust skill` first. Read the skill: it has the exact
  JSON contracts. Never guess a command; `uvx python2rust --help` lists them.

Plan
1. Measure: `uvx python2rust coverage <python src> --json`. Pick the smallest module with the highest share
   of clean functions. Port in this order: models and enums, pure functions, async services, HTTP routes.
2. Translate one module: `uvx python2rust translate <module.py> -o <rust crate>/src/ --json`.
3. List the work: `uvx python2rust todos <module.py> -o <rust crate>/src/ --json`. Each item has the Python
   snippet, the Rust context and an instruction.
4. Fix every `todo!()` by hand from its snippet. Edit only the `todo!()` span, keep the surrounding
   generated code, and keep behaviour identical to the Python (error cases, defaults, order of checks).
5. Verify: `uvx python2rust check <rust crate>/src/ --deps-from <rust crate>/Cargo.toml --json`, then
   `cargo test`. Fix by category until both pass. Do not silence errors with `unwrap()`, `as any`-style
   escapes or `#[allow]`.
6. Port the Python tests for the module and make them pass against the Rust code.
7. Commit one module at a time, then repeat from step 1.

Rules
- Items marked `needs_review: true` (auth, tokens, SQL writes, outbound HTTP, crypto, permissions) must be
  listed in your final report for a human to review. Do not mark them done yourself.
- If python2rust emits a wrong translation (not just a TODO), do not hand-patch it quietly: write the
  Python snippet, the wrong Rust and the correct Rust into `PYTHON2RUST_FEEDBACK.md` so the tool can be
  fixed.
- Never delete the Python original until the Rust version passes the ported tests.
- Stop and ask when the Python behaviour is unclear or relies on dynamic features (`getattr`, `**kwargs`
  forwarding, monkeypatching).

Report at the end: modules ported, tests passing, the review list, the feedback file, and what is left.
````

For a web framework port (FastAPI to Axum), add: "Port routes after their models, keep every status
code, path and response model, and compare the generated OpenAPI with the original."

### MCP server

`pip install 'python2rust[mcp]'`, then register `python2rust mcp` (stdio) with your MCP client. Tools:
`translate_source`, `list_todos`, `explain_diagnostic`, `check_rust`, `coverage`; each returns the same
JSON as the CLI. File paths the tools read are limited to `--root` (default: the working directory).

## Exit codes and JSON

Every command takes `--json`: stdout is then exactly one JSON document and human text goes to stderr
(`--quiet` silences it). Nothing is ever interactive; `-` reads stdin; output order is stable.

| code | meaning |
|---|---|
| 0 | ok: no TODOs, no error diagnostics (`check`: it compiles) |
| 1 | translated, but TODOs, error diagnostics or compile errors remain |
| 2 | usage error (bad flag, missing path, invalid config) |
| 3 | internal error, or a missing optional dependency |

`python2rust schema [translate|todos|coverage|check|...]` prints the JSON Schema of each output.

```jsonc
// python2rust translate shop.py --json  (abridged)
{"schema_version": 1, "command": "translate", "ok": false,
 "summary": {"files": 1, "files_clean": 0, "files_with_todos": 1, "todo_count": 1, "...": "..."},
 "files": [{"file": "shop.py", "status": "todo", "rust_path": null, "rust": "pub fn add(...) ...",
            "stats": {"functions_total": 2, "functions_clean": 1, "models_total": 0, "models_clean": 0, "todo_count": 1},
            "diagnostics": [{"code": "PY2RS005", "severity": "warning", "file": "shop.py", "line": 6, "col": 0,
                             "construct": "function-body", "message": "...", "hint": "..."}],
            "todos": ["..."]}]}

// python2rust todos shop.py -o out --json  (the agent hand-off contract, abridged)
{"count": 1, "todos": [{
  "id": "T1", "code": "PY2RS005", "kind": "function-body", "file": "shop.py", "line": 6,
  "python_snippet": "def get(o, name: str):\n    return getattr(o, name)",
  "rust_context": "pub fn get(o: (), name: String) -> () {", "rust_line": 8, "rust_file": "out/shop.rs",
  "needs_review": false, "review_reason": null,
  "instruction": "Replace the todo!() for T1 ... at out/shop.rs:8 with Rust that does what the Python at shop.py:6 does. ..."}]}
```

## Configuration

`--config project.toml` carries what the translator cannot guess about your project: `import_map`
(Python module to Rust path), `library_map` (third-party call to crate API), `type_map` and
`review_patterns` (what to flag for review). Keep it outside the generated output and re-translate
after changing it.

## python2rust and py2many

[py2many](https://github.com/py2many/py2many) (MIT) is the established Python transpiler and a major
influence here. It is the better choice when you want **many target languages** (C++, Go, Kotlin,
Julia, Dart, Nim, V, Zig, Rust and more) from one tool, when your Python is small, self-contained and
often **unannotated** (it infers types), or when you want a mature, widely used project with years of
testing. Its Rust backend is its most developed one.

python2rust makes different trade-offs, aimed at porting large, *typed* application code with an
agent in the loop:

| | py2many | python2rust |
|---|---|---|
| Targets | many languages | Rust only |
| Input | Python with type inference, wide version range | annotated Python, 3.14 syntax |
| Middle layer | rewrites and inference on the Python AST, code emitted per language | a typed IR between Python and a Rust emitter |
| Unsupported code | may raise, or be approximated depending on the node | always a `todo!()` plus a diagnostic; nothing is dropped silently |
| Output for tools | formatted source | source + diagnostics JSON + per-file `.todo.json` + stable `PY2RS<NNN>` codes + JSON Schemas |
| Validation | none built in | `check` compiles the output in a scratch crate and maps errors back to Python lines |
| Interface | CLI | CLI with `--json` everywhere, MCP server, bundled agent skill |

The difference we care about most is a policy: in our own experiments on an annotated,
async-heavy codebase, constructs such as `async`/`await`, `try`/`except`, dict comprehensions and
walrus assignments were unsupported in py2many 0.9 (or produced Rust that did not parse), and some constructs (for example `**kwargs`) were
dropped without a diagnostic. python2rust treats an untranslated construct as data an agent can act
on. That is a design choice for this use case, not a verdict on py2many; versions change, so measure on
your own code. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for what we took from it.

## Development

```bash
uv sync                      # installs the dev tools
uv run pytest                # fast: CLI contract tests, MCP in-memory tests, cargo tests (skipped without cargo)
uv run ruff check && uv run ruff format --check && uv run ty check
uv build
```

Contributions are welcome; read [AGENTS.md](AGENTS.md) first (public repo: only synthetic examples).
Licensed under the [MIT License](LICENSE).
