# AGENTS.md

Instructions for AI agents that **use** python2rust to port Python to Rust, and (at the end) for
agents that **work on** this repository. `python2rust skill` prints a self-contained version of the
first part, with the JSON contracts and a worked example.

## Start here

To port a project, follow this flow from the project root. Every command takes `--json`;
`uvx python2rust status --json` always names the phase and the exact next command, so run it whenever you are unsure.

1. `uvx python2rust init --questions --json` prints the interview: questions with `id`, `why_it_matters`,
   `options` (each with its `consequence`), a `default` and `ask_human`.
2. **Ask the human ALL the questions in ONE message.** Show every question with its options, the consequences and the
   default. Skip a question whose `only_if` does not hold. Questions with `ask_human: true` need the human's
   decision. For the others, show the default and let the human override it.
3. Put the answers in `answers.json` (`{"question id": value}`; lists for `multi` and `list` questions) and run
   `uvx python2rust init --answers answers.json` (or repeated `--answer id=value`). A wrong id or value is exit 2 and
   names the allowed values. This writes `python2rust.toml` and `.python2rust/state.json`.
4. `uvx python2rust plan --json` orders the units (import cycles are one unit, leaves first) and writes
   `.python2rust/plan.json`.
5. Loop until `status` says `complete`: `uvx python2rust next --json` returns one unit as a brief (files, tests,
   decisions, exact commands, acceptance criteria) and refreshes `PORTING.md`; port the unit with the commands in the
   brief (`port`, `todos`, `apply`, `verify`; they work on the whole project and narrow to the unit
   with `--unit UNIT`, so imports between units resolve and the crate keeps every unit); then `uvx python2rust done UNIT --json`. Exit 1 lists exactly what is
   missing: fix it and run `done` again.
6. Report: units done, what `done` could not verify, and the `review_queue` from `status`.

Never answer an `ask_human` question on the human's behalf. Use `--defaults` only when the human told you to take
the defaults, never pass `--force` or `--reviewed` yourself (a human confirms reviews with `done UNIT --reviewed`),
and never run `--run-python` unless the human answered `run_python: yes` (it executes their code). The
equivalence tier needs `done UNIT --run-python` on that run; without it `done` records the unit at the tier that
actually ran (`compiled` or `tested`, never `verified`) and prints the command to add the flag.

## Using python2rust in an agent loop

python2rust translates the typed subset of Python mechanically. What it cannot translate is never
dropped: it becomes a `todo!()` in the Rust and an entry in a machine-readable list. You close that
list.

```bash
uvx python2rust doctor --json                              # python, rustfmt, cargo, config
uvx python2rust translate src/ -o rust/ --json             # 1. translate (exit 1 = TODOs remain)
uvx python2rust todos src/ -o rust/ --json                 # 2. the work list, one object per TODO
# 3. for each TODO, submit ONLY the replacement for its todo!():
uvx python2rust apply <TODO_ID> --patch fix.rs --json       #    stored in .python2rust/patches/, gated and compiled
uvx python2rust check rust/ --deps-from Cargo.toml --json  # 4. compile in a scratch crate
# 5. repeat 3-4; stop when check exits 0 and no TODO is left that you have not handled
```

Or let the tool drive the loop: `uvx python2rust port src/ -o rust/` (a dry run that prints the tasks it would
send) and `... --agent cmd --agent-cmd "claude -p"` (or `--agent anthropic|openai|azure --model NAME`) to repair
with a model. Nothing leaves the machine unless `--agent` is set.

Exit codes, for every command: `0` ok, `1` TODOs or error diagnostics remain (or the result could not be
verified, for example without cargo), `2` usage error, `3` internal error (including a missing core), `4` the Rust
does not compile or verify (compile errors, a failing clippy/test/equiv rung, a fix rejected by `apply`). With `--json` stdout is exactly one JSON document (parse it, do not scrape text);
human text is on stderr. Nothing is interactive. `-` reads stdin.

### Rules

1. **Work from the todo, not from memory.** Each todo carries `python_snippet`, `rust_context`,
   `rust_line` and an `instruction`. Follow the instruction literally: write the replacement for that
   `todo!()` only (plus `use` lines), keep signatures, and submit it with `apply`.
2. **Never edit generated files. Submit fixes with `apply`.** Re-translating regenerates them and puts every
   stored fix back, so re-translating is always safe. `apply` rejects a patch containing `todo!`,
   `unimplemented!`, `unreachable!`, `unwrap`/`expect` (also as `Option::unwrap`), `panic!`, `loop {}`,
   `#[allow]`/`#[expect]`, `Default::default()`/`T::default()` stand-ins, `process::exit`, `unsafe`,
   `transmute`, `asm!`, `include*!`, `env!`, `#[path]` and build-script directives, and accepts one only if the
   function it touches compiles, every translated test that uses the module passes (tests that reach another
   open TODO are listed as `skipped-todo`; a TODO inside a test is refused) and, wherever it can be compared (a pure
   function with a JSON-able signature), the output equals the Python's. That comparison runs the Python, so it
   needs `--run-python` and the human's yes: without it an applicable function is `unverified` (stored, not
   accepted). `--no-equiv` accepts at check+tests and records `equiv: opted-out` and a lower `verified_level`;
   `not-applicable` (I/O, async, methods, non-JSON parameters) is accepted at check+tests and says why. `unverified`
   is also what you get when cargo is missing or the tests cannot run. `cfg!` / `#[cfg(...)]` are rejected: a
   patch must not behave differently under test. Do not look for ways around the gate, and NEVER edit or delete a test to make the Rust pass. Put project knowledge into
   the `--config` TOML (`import_map`, `library_map`, `type_map`, `review_patterns`) and re-translate,
   so the fix applies to every file and survives regeneration. Commit the hand-written Rust, not the
   raw generator output.
3. **Check after every TODO.** If `check` reports more errors than before, revert the edit and try a
   different approach. `cargo.status: "skipped"` means nothing was compiled: do not report success.
4. **Unknown code? `python2rust explain PY2RS<NNN>`** gives the meaning, the typical fix and a
   before/after example. `python2rust constructs` lists what is and is not supported.
5. **Escalate, do not guess.** A todo with `needs_review: true`, anything in a security-sensitive area
   (auth, crypto, secrets, subprocesses, ownership checks) and every `todo-by-design` construct
   (dynamic attribute access, `**kwargs` forwarding, `eval`, shared mutable state) must be reviewed by a
   human or a stronger model before it counts as done. Hand over the todo object unchanged.
6. **Compiling is not correct.** `check` proves the Rust type-checks, nothing more. For behaviour that
   matters, add tests on both sides and run `verify --level equiv --run-python` (it executes the user's Python in
   a child process with best-effort limits, not an OS sandbox, so only with the human's yes): it compares outputs and reports `passed`, `passed-judged`, `failed`
   (with a shrunk counterexample), `needs-judgement` or `not-applicable` (untested, never a pass). A judged
   pass on a `needs_review` function is never enough: it needs a rules-level pass or `--ack-review TODO_ID`.
   `python2rust contract` diffs a FastAPI app's OpenAPI document against the Rust one, generates a
   live `route_inventory_tests.rs` harness (`--generate-inventory-test`), and probes running servers
   for unrouted endpoints and auth-before-422 leaks (`--probe-url`).
   Run `python2rust review PATH --profile application|library --json` (BeautifulRust idioms +
   FastAPI/Axum hazards), `python2rust explain-lint LINT --json`, `python2rust layers DIR --json`
   (R1/R2/R4 layering ratchet), `python2rust fallbacks DIR --max 0 --json`,
   `python2rust scaffold fastapi -o DIR --name NAME [--front-door] --json` for layered Axum + Utoipa
   workspaces (with optional strangler-fig proxy), `python2rust record` / `replay --parity bytewise|technical`
   for whole-app HTTP/CLI parity, `python2rust rules add|list|rm` for persistent human rules injected
   into agent prompts, `python2rust go SRC -o CRATE --parity technical --cleanup` for the 4-stage
   token-efficient hybrid loop, and `python2rust obligations check` for the cutover gate (human-only
   `waive`/`attest`).
7. **Say what is left.** End every run with: files translated, TODOs closed, TODOs left (with ids),
   items flagged for review, `check` status. Never claim "done" while any of these is open.

Smaller models do well on one todo at a time (the todo object is self-contained). Give a stronger
model the whole file when todos depend on each other or when `check` errors are in code you did not
touch.

An MCP server (`python2rust mcp`, `pip install 'python2rust[mcp]'`) exposes the same loop as tools:
`translate_source`, `list_todos`, `explain_diagnostic`, `explain_lint`, `review_rust`, `check_layers`,
`list_rules`, `replay_cases`, `check_obligations`, `check_rust`, `coverage`, `apply_patch`, plus the workflow
tools `init_questions`, `init_apply`, `plan`, `next_unit`, `mark_done` and `status`. The tools that run cargo
(`check_rust`, `apply_patch`, coverage levels check and above) are off unless the server is started with
`--allow-compile`: cargo executes code and these tools compile Rust a model supplied. Tell the human before
enabling it.

## Working on this repository

- This is a **public** project: no code, file names, import maps, URLs, secrets or fixtures from any
  private codebase. Tests and examples use small synthetic Python. Project-specific mappings belong in a
  user-supplied `--config` file outside the repo.
- Layout (one line per folder in `docs/ARCHITECTURE.md`): `src/python2rust/` has `cli/` (argparse
  commands, `ops.py` shared with the MCP server), `verify/` (`check.py`, `ladder.py`, `equiv/`),
  `agent/` (patch overlay and gate, `apply`, the repair loop, model backends), `workflow/` (init, plan,
  next, done, status), `report/` (JSON Schemas, explain, constructs, eval, contract), `server/` (MCP),
  `skill/`, and `core/` (the translator, behind the contract in `docs/ARCHITECTURE.md`). `tests/_stub_core.py` is a test-only stand-in core (never shipped); the suite
  runs against the real core.
- Setup and checks: `uv sync`, `uv run pytest`, `uv run ruff check`, `uv run ruff format --check`,
  `uv run ty check`, `uv build`.
- Keep the CLI fast to start: argparse and the standard library only; import the core and the MCP SDK
  lazily inside the commands that need them.
- Changing a `--json` document means changing `schemas.py`, `skill/SKILL.md` and the contract tests in
  the same commit. Diagnostic codes are append-only (`PY2RS<NNN>`); add an explanation to `explain.py`
  for every new code.
- Never silently drop anything: an unsupported construct is a `todo!()` plus a diagnostic.
