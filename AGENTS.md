# AGENTS.md

Instructions for AI agents that **use** python2rust to port Python to Rust, and (at the end) for
agents that **work on** this repository. `python2rust skill` prints a self-contained version of the
first part, with the JSON contracts and a worked example.

## Using python2rust in an agent loop

python2rust translates the typed subset of Python mechanically. What it cannot translate is never
dropped: it becomes a `todo!()` in the Rust and an entry in a machine-readable list. You close that
list.

```bash
uvx python2rust doctor --json                              # python, rustfmt, cargo, config
uvx python2rust translate src/ -o rust/ --json             # 1. translate (exit 1 = TODOs remain)
uvx python2rust todos src/ -o rust/ --json                 # 2. the work list, one object per TODO
# 3. for each TODO: edit rust/<file>.rs at `rust_line`, replacing only the todo!() span
uvx python2rust check rust/ --deps-from Cargo.toml --json  # 4. compile in a scratch crate
# 5. repeat 3-4; stop when check exits 0 and no TODO is left that you have not handled
```

Exit codes, for every command: `0` ok, `1` TODOs / errors / compile errors remain, `2` usage error,
`3` internal error. With `--json` stdout is exactly one JSON document (parse it, do not scrape text);
human text is on stderr. Nothing is interactive. `-` reads stdin.

### Rules

1. **Work from the todo, not from memory.** Each todo carries `python_snippet`, `rust_context`,
   `rust_line` and an `instruction`. Follow the instruction literally and change only that span (plus
   `use` lines). Do not rewrite the file, rename items or change signatures.
2. **Never edit generated files blindly.** Re-translating overwrites them. Put project knowledge into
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
   matters, add tests (or replay recorded inputs) on both sides.
7. **Say what is left.** End every run with: files translated, TODOs closed, TODOs left (with ids),
   items flagged for review, `check` status. Never claim "done" while any of these is open.

Smaller models do well on one todo at a time (the todo object is self-contained). Give a stronger
model the whole file when todos depend on each other or when `check` errors are in code you did not
touch.

An MCP server (`python2rust mcp`, `pip install 'python2rust[mcp]'`) exposes the same loop as tools:
`translate_source`, `list_todos`, `explain_diagnostic`, `check_rust`, `coverage`.

## Working on this repository

- This is a **public** project: no code, file names, import maps, URLs, secrets or fixtures from any
  private codebase. Tests and examples use small synthetic Python. Project-specific mappings belong in a
  user-supplied `--config` file outside the repo.
- Layout: `src/python2rust/cli.py` (argparse CLI), `ops.py` (operations shared by CLI and MCP),
  `check.py` (cargo scratch crate), `schemas.py` (JSON Schemas), `mcp_server.py`, `explain.py`,
  `constructs.py`, `doctor.py`, `skill/SKILL.md`, `core/` (the translator, behind the contract in
  `docs/ARCHITECTURE.md`). `tests/_stub_core.py` is a test-only stand-in core (never shipped); the suite
  runs against the real core.
- Setup and checks: `uv sync`, `uv run pytest`, `uv run ruff check`, `uv run ruff format --check`,
  `uv run ty check`, `uv build`.
- Keep the CLI fast to start: argparse and the standard library only; import the core and the MCP SDK
  lazily inside the commands that need them.
- Changing a `--json` document means changing `schemas.py`, `skill/SKILL.md` and the contract tests in
  the same commit. Diagnostic codes are append-only (`PY2RS<NNN>`); add an explanation to `explain.py`
  for every new code.
- Never silently drop anything: an unsupported construct is a `todo!()` plus a diagnostic.
