<div align="center">

<img src="docs/assets/logo.svg" alt="python2rust logo" width="128" height="128">

# python2rust

**Typed Python in, Rust out, built for AI agents.**

Translates the typed subset of Python to Rust, never silently, and hands everything it cannot do
to an agent as a precise, machine-readable task.

[![CI](https://github.com/bmsuisse/python2rust/actions/workflows/ci.yml/badge.svg)](https://github.com/bmsuisse/python2rust/actions/workflows/ci.yml)
![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)
![Python 3.14+](https://img.shields.io/badge/python-3.14%2B-blue.svg)
![Status: alpha](https://img.shields.io/badge/status-alpha-orange.svg)

</div>

> **Alpha, available on PyPI.** Pydantic models, dataclasses, enums, typed functions, exceptions
> (`try`/`except`/`raise`), FastAPI routers/routes (`APIRouter`, `@router.*` → `#[utoipa::path]`,
> `HTTPException`, auth-first `Depends` TODOs), basic `async`/`await`, and multi-module projects
> translate with `utoipa` schemas, source maps, and a checked-output runtime crate (`python2rust-rt`,
> including the `fastapi` wire-compatibility feature). Includes [BeautifulRust](https://www.beautifulrust.dev/)-adapted
> lint profiles (`application` / `library`), static idiom & Axum hazard `review`, `explain-lint`,
> `scaffold fastapi`, monotonic `layers`/`fallbacks` ratchets, and `contract` OpenAPI diffing +
> route-inventory generation + live auth-before-422 probing. Classes, generators, arbitrary decorators,
> most of the async library (`gather`, tasks, locks), and most third-party libraries remain explicit
> `todo!()`s (`python2rust constructs` lists exactly what is covered; the status table below is
> generated from it).

## Start here: tell your agent

Point any coding agent (Claude Code, Codex, ...) at this page and give it one line:

````text
Port <path/to/python/src> to Rust with python2rust (https://github.com/bmsuisse/python2rust). Read its README and
AGENTS.md, run `uvx python2rust init --questions --json`, ask me those questions in a single message, then follow
`uvx python2rust status --json` until it says done. Report what needs my review.
````

The tool carries the process, so the agent does not have to guess it. Every command takes `--json` (one JSON
document on stdout; exit `0` ok, `1` something is missing, `2` usage error, `3` internal error, `4` does not
verify), nothing is interactive:

```bash
uvx python2rust init --questions --json      # 1. the interview, as JSON
# the agent asks the human ALL questions in ONE message: options, consequences and defaults
uvx python2rust init --answers answers.json  # 2. writes python2rust.toml and .python2rust/state.json
uvx python2rust plan --json                  # 3. units in dependency order, with difficulty and tests found
uvx python2rust next --json                  # 4. one unit as a brief: files, decisions, commands, acceptance
#   port the unit with the commands from the brief (port, todos, apply, verify)
uvx python2rust done UNIT --json             # 5. recorded only if the checks of your output tier pass
uvx python2rust status --json                # any time: phase, blockers, the exact next command, review queue
```

Repeat 4 and 5 until `status` says `complete`.

- **`init --questions`** asks about the goal of the port, the scope, how strict output equality must be (byte for
  byte, functionally the same, or functionally the same with an AI judge for the leftovers; floats are compared
  exactly unless you pick a tolerance), where trusted
  examples come from, whether your code may be **run** (equivalence executes it) or **sent to a model** (nothing
  leaves the machine unless you choose a backend), and a few style choices. Questions marked `ask_human` need
  your decision: the agent must never answer them for you. `init --answers FILE`, repeated `--answer id=value`
  or `--defaults` validate the answers (a bad id or value is exit 2 naming the allowed values) and write the
  config. Re-running `init` refuses to overwrite unless you pass `--force`.
- **`plan`** reads the code with `ast` only (your code is never imported or run): import cycles become one unit,
  units are ordered leaves first, easy first. Per unit it reports size, async code, exception classes, tests
  found, an estimate of what translates mechanically, risk flags and a difficulty score with reasons.
- **`next`** hands over the next unit as a self-contained brief (JSON, or markdown without `--json`) and keeps
  `PORTING.md` current: decisions from your answers, type and crate mapping notes, open questions. The brief's
  commands (`port`, `todos`, `verify`, `apply`, `done`) all work on the whole planned project and narrow to the
  unit with `--unit UNIT`: imports between units resolve, every unit stays in the one crate (`lib.rs` lists
  them all, modules named from the project root: `shop/__init__.py` is `mod shop`) and the tests that import
  the unit run.
- **`done UNIT`** runs the checks your output tier needs (`draft`: compiles; `verified`: plus the same output as
  the Python, which executes your code and so needs `done UNIT --run-python` on that run, after you answered
  `run_python: yes`; `production`: plus clippy and tests) and records the unit only if they pass. The recorded
  tier says what actually ran (`compiled`, `tested`, `verified`, `production`): without `--run-python` a
  `verified` unit is recorded as `compiled`, and `done` says equivalence was not verified and prints the
  command to run. Otherwise it exits 1 with the exact list of what is missing (every `todo!()` left, wherever
  it is).
  Work flagged for human review stays in the review queue until a human runs `done UNIT --reviewed`.
- **`status`** always answers: phase (`init needed`, `plan needed`, `porting`, `verifying`, `complete`), current
  unit, blockers, the exact next command, open questions and the review queue.

The same operations are MCP tools (`init_questions`, `init_apply`, `plan`, `next_unit`, `mark_done`, `status`).

## Why

Porting a large Python codebase to Rust is mostly mechanical work with a few hard parts. The usual tools
either approximate silently or give up on the file. python2rust is built around three rules:

- **Never silent.** Whatever it cannot translate becomes a loud `todo!()` in the output, a diagnostic with a
  stable `PY2RS<NNN>` code, and a self-contained hand-off task. Nothing is dropped quietly.
- **Agent-first.** Every command speaks JSON, nothing is interactive, exit codes are documented, and it ships an
  MCP server and a bundled agent skill. An agent can drive the whole loop without a human reading output.
- **Proven, not claimed.** Output is verified by a ladder (parse, format, `cargo check`, clippy, tests) and every
  Rust line maps back to the Python line it came from.

## How it works

```mermaid
flowchart LR
    A[Typed Python] --> B[translate]
    B --> C[Rust + .todo.json + diagnostics]
    C --> D{cargo check}
    D -- errors --> E[fix each todo!: stored fix, compiler suggestion, or agent]
    E --> D
    D -- clean --> F[verified Rust]
```

1. `translate` produces Rust, a source map back to the Python, and one task per `todo!()`.
2. `check` and `verify` compile the result and map every error to a Python line.
3. An agent (or a person) fixes only what failed. Accepted fixes are stored under `.python2rust/patches/` and
   re-applied on the next translate, so a fix is only ever paid for once.
4. Repeat until it compiles. `python2rust port` runs this loop for you.

**One command.** `python2rust port` translates, compiles the whole crate once per round, groups the errors per
function through the source map, and repairs only what fails, cheapest fixer first: a stored fix, the compiler's own
suggested edits, then a model, with a stronger one after a few failed rounds. Every candidate passes the anti-cheat
gate and a re-check before it is kept, and stops are explicit (converged, budget, no progress). It prints a JSON round
log (errors before and after, functions fixed per tier, tokens, seconds).

```bash
uvx python2rust port src/ -o rust/                                         # dry run: prints the tasks it WOULD send
uvx python2rust port src/ -o rust/ --agent cmd --agent-cmd "claude -p"     # any CLI agent: task JSON in, patch JSON out
uvx python2rust port src/ -o rust/ --agent anthropic --model <model>       # or openai / azure, keys from the environment
```

**Token-efficient 4-stage hybrid loop (`go`) & real-world parity (`record` / `replay`).** Instead of burning tokens asking an AI to write every line of Rust from scratch, `python2rust go` combines mechanical transpilation (0 tokens) with surgical, parity-gated AI repair and cleanup:

1. **Record ground truth** (HTTP or CLI, 2× runs auto-detect nondeterministic timestamps/UUIDs):
   ```bash
   uvx python2rust record --kind http --url http://127.0.0.1:8000 --openapi openapi.json -o cases/
   ```
2. **Run the hybrid loop** with explicit `--parity bytewise` (exact bytes/headers/order) or `--parity technical` (canonical JSON, auto-wildcards, 422 shape parity, optional `--float-tolerance` and `--side-effect-cmd`), plus `--cleanup` to refactor *only* functions flagged by `review` while rolling back any edit that breaks parity:
   ```bash
   uvx python2rust go src/ -o rust/ --parity technical --cleanup --replay-dir cases/ --replay-url http://127.0.0.1:8080 --agent cmd --agent-cmd "claude -p"
   ```
3. **Persist human corrections** (`python2rust rules add "use rust_decimal::Decimal for currency"`) so every repair/cleanup prompt and unit brief obeys them automatically.
4. **Cut over safely** with `python2rust scaffold fastapi -o rust/ --name myapp --front-door` (proxies unported routes to `UPSTREAM_PYTHON_URL` with `PYTHON_FALLBACK_LOG`) and `python2rust obligations check --openapi openapi.json --replay-dir cases/ --rust-dir rust/crates/` (human-only `waive`/`attest`).

**Privacy.** Nothing leaves your machine unless you choose an `--agent`. Without one, `port` is a dry run that lists the
exact tasks (the Python function, the generated Rust, the compiler errors, signatures of the items it uses) and sends
nothing. With one, the same text is sent and a notice says so; prompts are only printed with `--verbose`.

## Status

**Alpha. Expect TODOs.** Trust `python2rust constructs` (what is covered) and `python2rust coverage src/` (how much
of *your* code translates) over this README.

- Typed Python only. Unannotated code produces placeholders and diagnostics, not guesses.
- Dynamic Python (`getattr` with computed names, `**kwargs` forwarding, `eval`, metaclasses, shared mutable state)
  has no static Rust form. It is a TODO by design, always.
- A file that compiles is not a proven-equivalent file. `check` proves the Rust type-checks; behaviour needs tests
  on both sides (`verify --level equiv` compares outputs, see [docs/EQUIVALENCE.md](docs/EQUIVALENCE.md)).
- **Security.** `translate`, `todos`, `check`, `coverage`, `eval`, `explain`, `contract` and `port` never import,
  execute or `eval` your code: they only parse it with `ast`. Only `verify --level equiv --run-python` and `done UNIT --run-python` run your
  Python, in a child process with best-effort limits (network calls stubbed, memory and time capped; not an OS
  sandbox, so only run it on code you trust), and only when you pass that flag. `cargo` does execute code (build scripts,
  proc-macros), so the MCP server's compiling tools are off unless started with `--allow-compile`.

## What it is for

python2rust targets real application Python: typed functions, services, tools and worker jobs, with the
async code, `try`/`except` and library calls that go with them. It was built to port a production backend of
roughly 100k lines, and the mapping rules come from that port, not from guesses. FastAPI routes are one
supported profile, not the centre of the tool.

<!-- constructs:begin (generated by tools/readme_constructs.py; checked by a test) -->
183 constructs: **124 supported**, **40 partial** (a subset; the rest is an explicit TODO), **19 explicit TODO** today.

| Area | supported | partial | explicit TODO |
|---|---:|---:|---:|
| Expressions | 12 | 10 | 2 |
| Statements | 8 | 11 | 8 |
| Builtin functions | 27 | 0 | 0 |
| str / list / dict / set methods | 66 | 0 | 0 |
| Types | 3 | 0 | 0 |
| Models (pydantic, dataclass, enum, TypedDict) | 6 | 0 | 1 |
| Functions | 0 | 3 | 2 |
| Classes | 0 | 0 | 1 |
| Exceptions | 0 | 1 | 0 |
| Async | 1 | 0 | 4 |
| Modules | 0 | 2 | 0 |
| Projects (a directory as one crate) | 0 | 1 | 0 |
| Tests (pytest, unittest, doctest) | 0 | 1 | 0 |
| Libraries (mapped calls only) | 0 | 10 | 0 |
| fastapi | 1 | 1 | 1 |

**Explicit TODO today** (stable codes, never silently dropped): `FastAPI Depends() -> extractor/middleware TODO (auth-before-422)`, `Yield expression`, `YieldFrom expression`, `async for`, `async with`, `asyncio.Lock / Semaphore / Queue`, `asyncio.create_task`, `asyncio.gather`, `asyncio.wait_for / timeout`, `decorators`, `generator function`, `global`, `nested async function`, `nested class`, `nested function`, `nonlocal`, `plain class / methods`, `try/except*`, `validators and computed fields`.

**Partial** (the common shapes are translated, the rest is a TODO): `*args / **kwargs parameters`, `Assign statement`, `Attribute expression`, `AugAssign statement`, `Await expression`, `BoolOp expression`, `Call expression`, `Compare expression`, `Delete statement`, `FastAPI / APIRouter route decorators -> #[utoipa::path]`, `For statement`, `Import statement`, `ImportFrom statement`, `JoinedStr expression`, `Lambda expression`, `Match statement`, `Name expression`, `NamedExpr expression`, `Raise statement`, `Subscript expression`, `Try statement`, `While statement`, `With statement`, `async def / await of coroutines`, `default arguments`, `exception classes (kind tree)`, `import (typing/pydantic/mapped/library)`, `module-level constant`, `multi-module projects`, `pytest / unittest / doctest -> #[test]`; mapped library calls: asyncio, base64, hashlib, html, json, math, re, time, urllib, uuid.

Run `python2rust constructs` for the full list with codes. The test suite fails if this block drifts.
<!-- constructs:end -->

Do not expect a large codebase to port with one command. Models and plain logic come out mechanically and are
checked for compiling **and** producing the same output; the rest is closed task by task by an agent. The status above is
generated from the translator's own construct list, and `python2rust coverage` reports what your own code gets.

## Quickstart

```bash
# once published to PyPI; until then: uvx --from git+https://github.com/bmsuisse/python2rust python2rust ...
uvx python2rust translate shop.py                    # Rust on stdout, summary on stderr
uvx python2rust translate src/ -o rust/              # a directory: rust/**.rs + .todo.json + .diagnostics.json
uvx python2rust todos src/ -o rust/ --json           # the agent work list
uvx python2rust check rust/ --deps-from Cargo.toml   # cargo check in a scratch crate, errors by category
uvx python2rust explain PY2RS001                     # what a diagnostic means and how to fix it
uvx python2rust coverage src/                        # corpus metrics as a markdown table
```

| Command | What it does |
|---|---|
| `translate` | Python to Rust, plus diagnostics, source map and tasks |
| `todos` | the agent hand-off list, one task per `todo!()` |
| `check` / `verify` | compile the output and map errors to Python lines; `verify` climbs a ladder of checks |
| `apply` | store an agent's fix for a task, behind an anti-cheat gate |
| `port` | the one-command loop: translate, compile, repair (dry run unless `--agent` is set) |
| `contract` | diff a Python OpenAPI document against the Rust one (experimental) |
| `eval` / `coverage` | metrics over a corpus |
| `explain` / `constructs` / `schema` | documentation for diagnostics, supported constructs and JSON output |
| `mcp` / `skill` / `doctor` | MCP server, the bundled agent skill, environment check |

`python2rust` and `py2rust` are the same program. It needs Python 3.14 or newer; `rustfmt` and `cargo` are needed
only for formatting and `check` (`python2rust doctor` reports what is available).

## Use it with an agent

`python2rust skill` prints a ready-to-use agent skill with the exact JSON contracts, and [AGENTS.md](AGENTS.md)
holds the rules (never edit generated files blindly, always verify, escalate review items). For MCP clients:
`pip install 'python2rust[mcp]'`, then register `python2rust mcp` (stdio). The tools are `translate_source`,
`list_todos`, `explain_diagnostic`, `check_rust`, `coverage`, `apply_patch` and the workflow tools, each returning the
same JSON as the CLI. Files the tools read are limited to `--root` (default: the working directory). The tools that
run cargo (`check_rust`, `apply_patch`, coverage levels check and above) are off unless the server is started with
`--allow-compile`: cargo executes code, and these tools compile Rust that a model supplied. That compile runs in an OS
sandbox (no network, file reads confined to the scratch crate, the cargo/rustup homes and the toolchain): `sandbox-exec`
on macOS, `bwrap` on Linux. Without one the server refuses to compile unless it is started with
`--allow-unsandboxed-compile`.

<details>
<summary><b>Start a port: a prompt to give your agent</b></summary>

Paste this into Claude Code, Codex or any coding agent that can run shell commands. Replace the three values in
angle brackets first.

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
4. Fix every `todo!()` from its snippet and submit the fix with `uvx python2rust apply <TODO_ID> --patch FILE`
   (or `-` for stdin). NEVER edit the generated files: `apply` stores the fix and every re-translate puts it back, so
   re-translating is always safe. Keep behaviour identical to the Python (error cases, defaults, order of checks).
   `apply` accepts a fix only if it compiles, every translated test that uses the module passes (tests are never
   fixed: a TODO inside a test is refused) and, for a pure function with a JSON-able signature, the output equals
   the Python's: that needs `--run-python` (the Python runs in a best-effort-limited child process, not an OS sandbox: ask your human first); without it the
   fix is stored as `unverified`. `--no-equiv` opts out and is recorded as "check+tests, not equivalence".
   Or let `uvx python2rust port <python src> -o <rust crate>` do the loop (add `--agent` to let it call a model).
5. Verify: `uvx python2rust check <rust crate>/src/ --deps-from <rust crate>/Cargo.toml --json`, then
   `cargo test`. Fix by category until both pass. `apply` rejects `todo!`, `unwrap`, `expect`, `panic!`,
   `#[allow]`, `Default::default()` stand-ins and `unsafe`: do not try to get around that, and never edit or delete a
   test to make the Rust pass.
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

For a web framework port (FastAPI to Axum), add: "Port routes after their models, keep every status code, path
and response model, and compare the generated OpenAPI with the original."

</details>

<details>
<summary><b>Exit codes and JSON output</b></summary>

Every command takes `--json`: stdout is then exactly one JSON document and human text goes to stderr (`--quiet`
silences it). Nothing is ever interactive; `-` reads stdin; output order is stable.

| code | meaning |
|---|---|
| 0 | ok: no TODOs, no error diagnostics (`check`: it compiles) |
| 1 | translated, but TODOs or error diagnostics remain, or the result could not be verified (for example no cargo) |
| 2 | usage error (bad flag, missing path, invalid config) |
| 3 | internal error, or a missing core or optional dependency |
| 4 | the Rust does not compile or verify: compile errors, a failing rung (clippy, test, equiv), a rejected fix |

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
  "id": "t3f9a1c2e", "code": "PY2RS005", "kind": "function-body", "file": "shop.py", "line": 6,
  "python_snippet": "def get(o, name: str):\n    return getattr(o, name)",
  "rust_context": "pub fn get(o: (), name: String) -> () {", "rust_line": 8, "rust_file": "out/shop.rs",
  "needs_review": false, "review_reason": null,
  "instruction": "Replace the todo!() for t3f9a1c2e ... at out/shop.rs:8 with Rust that does what the Python at shop.py:6 does. ..."}]}
```

Task ids are stable content hashes (`t` plus eight hex digits, like `t3f9a1c2e`); `python2rust schema` is the
contract to rely on for the exact fields.

</details>

## Configuration

`--config project.toml` carries what the translator cannot guess about your project: `import_map` (Python module to
Rust path), `library_map` (third-party call to crate API), `type_map` and `review_patterns` (what to flag for
review). Keep it outside the generated output and re-translate after changing it.

## python2rust and py2many

[py2many](https://github.com/py2many/py2many) (MIT) is the established Python transpiler and a major influence
here. Choose it when you want **many target languages** (C++, Go, Kotlin, Julia, Dart, Nim, V, Zig, Rust and more)
from one tool, when your Python is small, self-contained and often **unannotated** (it infers types), or when you
want a mature project with years of testing. Its Rust backend is its most developed one.

python2rust makes different trade-offs, aimed at porting large, *typed* application code with an agent in the loop:

| | py2many | python2rust |
|---|---|---|
| Targets | many languages | Rust only |
| Input | Python with type inference, wide version range | annotated Python, 3.14 syntax |
| Middle layer | rewrites and inference on the Python AST, code emitted per language | a typed IR between Python and a Rust emitter |
| Unsupported code | may raise, or be approximated depending on the node | always a `todo!()` plus a diagnostic |
| Output for tools | formatted source | source, diagnostics JSON, per-file task list, stable codes, JSON Schemas |
| Validation | none built in | compiles the output and maps errors back to Python lines |
| Interface | CLI | CLI with `--json` everywhere, MCP server, bundled agent skill |

The difference we care about most is a policy. In our own experiments on an annotated, async-heavy codebase,
`async`/`await`, `try`/`except`, dict comprehensions and walrus assignments were unsupported in py2many 0.9 (or
produced Rust that did not parse), and some constructs such as `**kwargs` were dropped without a diagnostic.
python2rust treats an untranslated construct as data an agent can act on. That is a design choice for this use
case, not a verdict on py2many; versions change, so measure on your own code. [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
describes what we took from it.

## Development

```bash
uv sync                      # installs the dev tools
uv run pytest                # CLI contract tests, MCP in-memory tests, cargo tests (skipped without cargo)
uv run ruff check && uv run ruff format --check && uv run ty check
uv build
```

Contributions are welcome. Read [AGENTS.md](AGENTS.md) first; this is a public project, so examples and tests use
only synthetic code. Licensed under the [MIT License](LICENSE).
