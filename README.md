<div align="center">

<img src="docs/assets/logo.svg" alt="python2rust logo" width="128" height="128">

# python2rust

**Typed Python in, verified Rust out — built for AI agents without burning tokens.**

Mechanically translates typed Python (including Pydantic & FastAPI) into Rust at **0 tokens**,
never drops anything silently, and drives a parity-gated agent loop to close `todo!()`s and
polish the output into idiomatic Rust.

[![CI](https://github.com/bmsuisse/python2rust/actions/workflows/ci.yml/badge.svg)](https://github.com/bmsuisse/python2rust/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/python2rust.svg)](https://pypi.org/project/python2rust/)
![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)
![Python 3.14+](https://img.shields.io/badge/python-3.14%2B-blue.svg)

</div>

## Start here: tell your agent

Point any coding agent (Claude Code, Codex, Cursor, …) at this repo and give it one line:

````text
Port <path/to/python/src> to Rust with python2rust (https://github.com/bmsuisse/python2rust). Read its README and
AGENTS.md, run `uvx python2rust init --questions --json`, ask me those questions in a single message, then follow
`uvx python2rust status --json` until it says done. Report what needs my review.
````

Every command speaks JSON (`--json` → one JSON document on stdout, commentary on stderr), nothing
is interactive, and exit codes are uniform (`0` ok · `1` findings/TODOs/unverified · `2` usage ·
`3` internal · `4` does not compile/verify):

```bash
uvx python2rust init --questions --json      # 1. interview questions (options, consequences, defaults)
# ask the human ALL questions in ONE message (never answer ask_human questions yourself)
uvx python2rust init --answers answers.json  # 2. writes python2rust.toml + .python2rust/state.json
uvx python2rust plan --json                  # 3. dependency-ordered units (cycles grouped, leaves first)
uvx python2rust next --json                  # 4. self-contained unit brief + refreshes PORTING.md
# port the unit via `go` / `port` / `todos` / `apply` / `verify` / `review`
uvx python2rust done UNIT --json             # 5. records unit only when required ladder rungs pass
uvx python2rust done UNIT --run-python --json #    adds equivalence verification (otherwise tier stays compiled/tested)
uvx python2rust status --json                # any time: phase, blockers, next command, review queue
```

Without `--run-python` (after human consent `run_python: yes`), `done` records only the tier that
actually ran (`compiled` or `tested`, never `verified`). Work flagged `needs_review` stays in the
review queue until a human confirms with `done UNIT --reviewed`.

---

## Why `python2rust`

- **Zero-token mechanical leverage.** Models, enums, typed logic, exceptions, and FastAPI route
  skeletons come out mechanically before a single LLM token is spent. `python2rust go` reports
  exact mechanical-vs-AI leverage (`mechanical_lines`, `mechanical_pct`, `tokens_by_stage`).
- **Never silent.** Unsupported constructs become loud `todo!()`s with stable `PY2RS<NNN>`
  diagnostic codes, exact Python/Rust line maps, and self-contained hand-off tasks.
- **Real-world parity (`--parity bytewise | technical`).** Choose exact bytewise equality or
  real-world technical parity (canonical JSON, 2×-run auto-detected nondeterminism wildcards for
  timestamps/UUIDs, optional `--float-tolerance`, FastAPI 422 `loc` shape parity, and
  `--side-effect-cmd` DB/webhook checks).
- **Parity-gated AI cleanup.** BeautifulRust + Axum static `review` flags only unidiomatic hunks
  (never whole files), and `go --cleanup` automatically rolls back any refactor that breaks
  `cargo check`, worsens findings, or regresses parity.
- **Anti-cheat & human-owned cutover.** `apply` rejects `unwrap()`, `panic!`, `#[allow]`,
  `unsafe`, and `Default::default()` stand-ins; `obligations waive|attest` are CLI-only human
  commands (no MCP tool can waive coverage).

---

## The 4-stage token-efficient hybrid loop (`go`)

```mermaid
flowchart LR
    A[Typed Python] --> B["Stage 0 (0 tokens)<br/>translate + AutofixFixer"]
    B --> C["Stage 1 (span-only AI)<br/>compile &amp; todo!() repair"]
    C --> D["Stage 2 (minimal diffs)<br/>parity repair: bytewise | technical"]
    D --> E["Stage 3 (flagged hunks only)<br/>--cleanup (BeautifulRust / Axum)"]
    E -- "regresses compile or parity" --> D
    E -- "all green" --> F["Cutover Gate<br/>obligations check"]
```

### 1. Record ground truth (HTTP or CLI)

Runs each case **twice** by default (`--runs 2`) against the reference Python app to auto-detect
nondeterministic fields/lines (timestamps, UUIDs, request IDs). Can auto-seed baseline +
auth-before-422 trap cases straight from an OpenAPI spec:

```bash
uvx python2rust record --kind http --url http://127.0.0.1:8000 \
  --openapi openapi.json --inputs cases.jsonl -o cases/

# Replay against Rust (fast single-case loop with --case NAME; deterministic CI report)
uvx python2rust replay cases/ --url http://127.0.0.1:8080 \
  --parity technical --float-tolerance 1e-6 --report-out replay-report.md
```

### 2. Run the hybrid loop (`go`)

```bash
# Dry run (default --agent none): prints exact minimal tasks & leverage telemetry, sends nothing
uvx python2rust go src/ -o rust/ --parity technical --cleanup

# With any CLI agent or API backend (nothing leaves the machine unless --agent is set)
uvx python2rust go src/ -o rust/ \
  --parity technical --cleanup \
  --replay-dir cases/ --replay-url http://127.0.0.1:8080 \
  --agent cmd --agent-cmd "claude -p" \
  --budget-tokens 40000
```

### 3. Persist human corrections (`rules`)

Record a convention once — every subsequent repair prompt, cleanup prompt, and unit brief obeys it
automatically:

```bash
uvx python2rust rules add "Use rust_decimal::Decimal for currency fields"
uvx python2rust rules add "Map missing items to ApiError::not_found" --scope fn:get_item
uvx python2rust rules list
```

### 4. FastAPI → Axum + Utoipa cutover harness

```bash
# 1. Start with a clean layered Axum + Utoipa workspace (plus optional strangler-fig proxy)
uvx python2rust scaffold fastapi -o rust/ --name shop --front-door

# 2. Enforce BeautifulRust idioms + Axum hazards (401/403 before 422, multi-path routes!() panic, lock-across-await)
uvx python2rust review rust/crates/ --profile application --lint-ratchet rust/

# 3. Shrink-only layering & fallback ratchets (R1 no HTTP in domain, R2 no DB in HTTP, R4 pure route tables)
uvx python2rust layers rust/crates/ --baseline rust/layers-ratchet.json
uvx python2rust fallbacks rust/crates/ --max 0

# 4. OpenAPI diff + generated live Router inventory test + live auth-before-422 probing
uvx python2rust contract openapi-py.json openapi-rs.json \
  --generate-inventory-test rust/crates/shop-api/tests/route_inventory.rs \
  --probe-url http://127.0.0.1:8080

# 5. Unified cutover gate (human-only waive/attest — never exposed to MCP agents)
uvx python2rust obligations check --openapi openapi-py.json --replay-dir cases/ --rust-dir rust/crates/
uvx python2rust obligations waive "route:DELETE /legacy" --reason "removed in v2" --by "alice"
```

With `--front-door`, unported routes (or any route toggled via `ROUTE_<METHOD>_<PATH>=python`) are
proxied to `UPSTREAM_PYTHON_URL` while logging every fallback to `PYTHON_FALLBACK_LOG` so you can
cut over route by route at 100% passing replay.

---

## Runtime crate (`python2rust-rt`)

Generated code targets [`python2rust-rt`](rt/README.md) (or inlines it with `--vendor-runtime`):

- **`unsafe_code = "forbid"`**, tiny default footprint (only `serde` + `serde_json`).
- Python semantics Rust spells differently: checked arithmetic (`add`/`sub`/`mul`/`pow` + `try_*`),
  Python floor division/modulo, negative & Unicode character slicing, `round_digits` (positive &
  negative digits, banker's rounding), `PyError` hierarchy, `Shared<T>` with `.into_inner()`
  zero-clone boundary unwrapping and `.with()` / `.with_mut()` guard scoping.
- Opt-in features: `regex` (bounded cache), `hash`, `base64`, `pydantic`, `fastapi` (`ApiError`,
  `Check`, `ValidationCollector`, last-value-wins `QueryMap`, Pydantic-shaped 422 builders),
  `axum` (`IntoResponse for ApiError`, `ValidatedJson<T>`, `LastWinsQuery`), and `arc`
  (`Send + Sync` poison-recovering `Shared<T>`).

---

## Status & supported constructs

**Alpha. Expect TODOs.** Trust `python2rust constructs` (what is covered) and
`python2rust coverage src/` (how much of *your* code translates) over prose.

- **Typed Python only.** Unannotated code produces explicit placeholders and diagnostics, never
  silent guesses. Dynamic Python (`getattr` with computed names, `**kwargs` forwarding, `eval`,
  metaclasses) is a TODO by design.
- **Security & privacy.** `translate`, `todos`, `check`, `coverage`, `eval`, `explain`, `review`,
  `layers`, `fallbacks`, `obligations`, `contract`, and `port`/`go` (with `--agent none`) never
  execute your Python or send anything off-machine. Only `--run-python` (`verify --level equiv`,
  `done`, `go`) executes Python (best-effort child process limits, not an OS sandbox). All CLI &
  MCP Cargo compiles run inside an OS sandbox (`sandbox-exec` on macOS, `bwrap` on Linux) unless
  explicitly opted out with `--allow-unsandboxed-compile`.

<!-- constructs:begin (generated by tools/readme_constructs.py; checked by a test) -->
267 constructs: **181 supported**, **69 partial** (a subset; the rest is an explicit TODO), **17 explicit TODO** today.

| Area | supported | partial | explicit TODO |
|---|---:|---:|---:|
| Expressions | 12 | 10 | 2 |
| Statements | 8 | 12 | 7 |
| Builtin functions | 29 | 0 | 0 |
| str / list / dict / set methods | 121 | 0 | 0 |
| Types | 3 | 0 | 0 |
| Models (pydantic, dataclass, enum, TypedDict) | 6 | 0 | 1 |
| Functions | 0 | 3 | 2 |
| Classes | 0 | 2 | 0 |
| Exceptions | 0 | 1 | 0 |
| Async | 1 | 0 | 4 |
| Modules | 0 | 2 | 0 |
| Projects (a directory as one crate) | 0 | 1 | 0 |
| Tests (pytest, unittest, doctest) | 0 | 1 | 0 |
| Libraries (mapped calls only) | 0 | 36 | 0 |
| fastapi | 1 | 1 | 1 |

**Explicit TODO today** (stable codes, never silently dropped): `FastAPI Depends() -> extractor/middleware TODO (auth-before-422)`, `Yield expression`, `YieldFrom expression`, `async for`, `asyncio.Lock / Semaphore / Queue`, `asyncio.create_task`, `asyncio.gather`, `asyncio.wait_for / timeout`, `decorators`, `generator function`, `global`, `nested async function`, `nested class`, `nested function`, `nonlocal`, `try/except*`, `validators and computed fields`.

**Partial** (the common shapes are translated, the rest is a TODO): `*args / **kwargs parameters`, `Assign statement`, `AsyncWith statement`, `Attribute expression`, `AugAssign statement`, `Await expression`, `BoolOp expression`, `Call expression`, `Compare expression`, `Delete statement`, `FastAPI / APIRouter route decorators -> #[utoipa::path]`, `For statement`, `Import statement`, `ImportFrom statement`, `JoinedStr expression`, `Lambda expression`, `Match statement`, `Name expression`, `NamedExpr expression`, `Protocol / ABC -> Rust trait`, `Raise statement`, `Subscript expression`, `Try statement`, `While statement`, `With statement`, `async def / await of coroutines`, `default arguments`, `exception classes (kind tree)`, `import (typing/pydantic/mapped/library)`, `module-level constant`, `multi-module projects`, `plain class / methods / inheritance`, `pytest / unittest / doctest -> #[test]`; mapped library calls: aiofiles, aiohttp, aiopath, asyncio, asyncpg, base64, collections, datetime, duckdb, functools, hashlib, hmac, html, httpx, itertools, json, math, numpy, orjson, os, pandas, pathlib, psycopg, psycopg2, psycopg_pool, re, requests, secrets, sqlalchemy, sqlite3, sqlmodel, time, tomllib, urllib, uuid, yaml.

Run `python2rust constructs` for the full list with codes. The test suite fails if this block drifts.
<!-- constructs:end -->

---

## Command reference

`python2rust` and `py2rust` are aliases. Requires Python 3.14+; `rustfmt` and `cargo` are only
needed for formatting and compiling (`python2rust doctor` checks your environment).

```bash
uvx python2rust translate shop.py                    # Rust on stdout, summary on stderr
uvx python2rust translate src/ -o rust/              # directory -> rust/**.rs + .todo.json + .diagnostics.json
uvx python2rust todos src/ -o rust/ --json           # agent hand-off work list
uvx python2rust check rust/ --deps-from Cargo.toml   # sandboxed cargo check mapped to Python lines
uvx python2rust explain PY2RS001                     # diagnostic explanation + before/after
uvx python2rust explain-lint unwrap_used             # BeautifulRust application vs library guidance
uvx python2rust coverage src/                        # corpus metrics as a markdown table
```

| Group | Commands | What they do |
|---|---|---|
| **Workflow** | `init`, `plan`, `next`, `done`, `status` | Structured multi-session migration interview, dependency planner, unit briefs, tier-gated progress |
| **Hybrid loop** | `go`, `port` | 4-stage token-efficient loop (raw transpile → autofix → compile/parity repair → parity-gated AI cleanup) |
| **Core loop** | `translate`, `todos`, `apply`, `check`, `verify` | Translate, list tasks, store gated fixes in `.python2rust/patches/`, climb `parse < fmt < check < clippy < test < equiv` |
| **Real-world parity** | `record`, `replay` | Black-box HTTP & CLI recording (2× nondeterminism detection, OpenAPI seeding, side effects) & `bytewise`/`technical` replay |
| **Rules & quality** | `rules`, `review`, `explain-lint` | Persistent human porting rules; BeautifulRust + FastAPI/Axum static reviewer & lint ratchet |
| **Backend cutover** | `scaffold`, `layers`, `fallbacks`, `contract`, `obligations` | Layered Axum + Utoipa (`--front-door`) scaffold, shrink-only ratchets, OpenAPI diff/probe, unified cutover gate |
| **Inspection & tools** | `coverage`, `eval`, `explain`, `constructs`, `schema`, `mcp`, `skill`, `doctor` | Metrics, diagnostic docs, JSON Schemas, stdio MCP server, bundled skill, environment check |

---

## MCP server & bundled skill

- **Skill:** `uvx python2rust skill` prints the self-contained agent skill; [AGENTS.md](AGENTS.md)
  holds the full agent operating rules.
- **MCP:** `pip install 'python2rust[mcp]'`, then register `python2rust mcp` (stdio).
  - Read-only / safe tools: `translate_source`, `list_todos`, `explain_diagnostic`, `explain_lint`,
    `review_rust`, `check_layers`, `list_rules`, `replay_cases`, `check_obligations`, `coverage`
    (level `none`), and workflow tools (`init_questions`, `init_apply`, `plan`, `next_unit`,
    `status`).
  - Compiling tools (`check_rust`, `apply_patch`, `mark_done`, `coverage` at `check`+) are off by
    default and require `--allow-compile` (sandboxed via `sandbox-exec` / `bwrap`).
  - `obligations waive` / `attest` and `rules add` / `rm` are intentionally CLI-only so humans
    keep control of policy and cutover sign-off.

<details>
<summary><b>Ready-to-paste prompt for coding agents</b></summary>

````text
You are porting a typed Python codebase to Rust with python2rust. Maximize mechanical leverage and
minimize hand-written boilerplate.

Setup
- Python source: <path/to/python/src>. Rust target crate: <path/to/rust/crate>.
- Run `uvx python2rust doctor --json` and `uvx python2rust skill` first. Never guess flags; every
  command supports `--json`.
- For FastAPI services, start from `uvx python2rust scaffold fastapi -o <rust crate> --name <name> --front-door`.

Loop
1. Measure: `uvx python2rust coverage <python src> --json`.
2. Record real-world ground truth if HTTP/CLI: `uvx python2rust record ... -o cases/`.
3. Run `uvx python2rust go <module.py> -o <rust crate> --parity technical --cleanup --json` (or
   translate + `todos` + `apply` one TODO at a time). NEVER edit generated files outside `apply`.
4. Check `uvx python2rust review <rust crate> --profile application --json` and `layers`/`contract`.
5. Keep all `needs_review: true` items (auth, crypto, SQL writes, permissions) in your final report
   for human sign-off. Never weaken tests or waive obligations yourself.
````

</details>

<details>
<summary><b>Exit codes & JSON contracts</b></summary>

| code | meaning |
|---|---|
| `0` | ok: no TODOs, no error diagnostics, checks/parity passed |
| `1` | findings/TODOs remain, parity failed, or result could not be verified |
| `2` | usage error (bad flag, missing path, invalid config) |
| `3` | internal error, or missing optional dependency (`mcp`) |
| `4` | does not compile or verify (compile errors, failing rung, fix rejected by anti-cheat gate) |

Run `python2rust schema [NAME]` for the draft 2020-12 JSON Schema of any command (`translate`,
`todos`, `check`, `verify`, `port`, `go`, `record`, `replay`, `rules`, `obligations`, `review`,
`explain-lint`, `layers`, `fallbacks`, `scaffold`, `contract`, `coverage`, …).

```jsonc
// python2rust todos shop.py -o out --json  (abridged hand-off task; IDs are content hashes)
{"count": 1, "todos": [{
  "id": "t3f9a1c2e", "code": "PY2RS005", "kind": "function-body", "file": "shop.py", "line": 6,
  "python_snippet": "def get(o, name: str):\n    return getattr(o, name)",
  "rust_context": "pub fn get(o: (), name: String) -> () {", "rust_line": 8, "rust_file": "out/shop.rs",
  "needs_review": false, "review_reason": null,
  "instruction": "Replace the todo!() for t3f9a1c2e at out/shop.rs:8 with Rust matching shop.py:6."}]}
```

</details>

---

## Configuration

`--config python2rust.toml` holds project-specific mappings so they survive every re-translate:
`import_map`, `library_map`, `type_map`, `review_patterns`, `[patch_gate]`, `[equivalence]`, and
`[rules]`.

---

## How `python2rust` compares

| | Write-from-scratch porting agents | [depyler](https://github.com/paiml/depyler) | [py2many](https://github.com/py2many/py2many) | `python2rust` |
|---|---|---|---|---|
| **Code authoring** | LLM writes 100% of Rust from scratch (high token cost) | Compiled Rust transpiler; inlines ~3,350-line `DepylerValue` runtime per file | Mechanical multi-language transpiler (no agent loop) | **Mechanical transpile first (0 tokens)** + surgical span-only AI repair & cleanup |
| **Classes, Traits, Pydantic & FastAPI** | Hand-written | Plain classes; Pydantic `BaseModel`s become empty structs with `const`s | Basic classes only | Plain classes (`struct` + `impl`, inheritance + `super().__init__`, `@property`, `@staticmethod`, `@classmethod`, class `const`s), **`Protocol` / `ABC` → Rust `trait` + `impl Trait`**, Pydantic (`serde` + wire validation), SQLAlchemy 2.0 / SQLModel (`sqlx::FromRow`), FastAPI → Axum + Utoipa |
| **Unsupported constructs** | Hand-written or guessed | Stubs or emits invalid Rust silently | May raise or approximate silently | Always explicit `todo!()` + stable `PY2RS<NNN>` diagnostic + hand-off task |
| **Semantic parity & overflow** | Record/replay (black-box) | Native `i32`/`i64` (silent wrap/overflow); synthetic tests | No parity harness | Checked arithmetic + Python div/mod/slicing/aliasing (`Shared<T>`); **both** unit `equiv` (Hypothesis vs CPython) and HTTP/CLI `record`/`replay` |
| **Idiom & backend guardrails** | Manual review | None built in | None built in | Built-in BeautifulRust + FastAPI/Axum `review`, `layers`, `fallbacks`, `contract`, `obligations` |
| **Interface** | CLI / MCP | Rust CLI binary (~10 ms startup) | CLI | `--json` CLI everywhere, JSON Schemas, MCP server, bundled skill |

### Snapshot vs [`paiml/depyler`](https://github.com/paiml/depyler) (`v4.1.3`)

Measured on `depyler`'s own first 20 top-level `examples/*.py` files and 6 public MIT Pydantic/HTTP modules (`s-bose/arrest` and `cutemarkets-python`):

| Suite | `depyler v4.1.3` (`transpile` + `rustc`) | `python2rust v0.11.0` (`verify --level clippy`) |
|---|---|---|
| **20 `depyler` top-level examples** | **2/20** compile · 67,497 lines emitted (~3,375 L/file) | **20/20 (100%)** `cargo check` pass (**11/20** `clippy -D warnings`, **10/20** zero-TODO) · 4,085 lines emitted (~204 L/file) |
| **27 `depyler` zero-TODO class examples** | — | **26/26** zero-TODO files `cargo check` pass (**100%**), 1 stub-`__init__` file emits honest `PY2RS013` |
| **6 MIT Pydantic/HTTP modules** | **3/6** compile (Pydantic models emptied to `{}` structs) · 20,575 lines emitted | **6/6** `cargo check` + `clippy -D warnings` pass (real `serde` structs) · 369 lines emitted |

Choose [depyler](https://github.com/paiml/depyler) when you want a fast standalone Rust binary with zero Python runtime dependency; choose [py2many](https://github.com/py2many/py2many) (MIT) when you want many target languages or unannotated Python type inference. See
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [NOTICE](NOTICE) for full attributions (including
[BeautifulRust](https://www.beautifulrust.dev/), MIT).

---

## Development

```bash
uv sync                                                      # install dev dependencies
uv run pytest                                                # full Python + Cargo test suite
uv run ruff check && uv run ruff format --check && uv run ty check
(cd rt && cargo test --all-features && cargo clippy --all-targets --all-features -- -D warnings)
uv build
```

Contributions are welcome. Read [AGENTS.md](AGENTS.md) first; this is a public repository, so all
examples and tests use synthetic code only. Licensed under the [MIT License](LICENSE).
