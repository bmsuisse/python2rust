# Agent workflow

The loop python2rust is built for. Each step has a machine-readable output; never parse the human text.

```
doctor -> translate -> todos -> (fix one todo!) -> check -> iterate -> review hand-off
```

| step | command | success looks like |
|---|---|---|
| 0 | `python2rust doctor --json` | `ok: true`; `cargo` and `rustfmt` present for steps 1 and 4 |
| 1 | `python2rust translate src/ -o rust/ --json` | exit 0, or exit 1 with `summary.todo_count > 0` |
| 2 | `python2rust todos src/ -o rust/ --json` | a list; each item is one self-contained task |
| 3 | edit `rust_file` at `rust_line`, replace only the `todo!()` span | the span is real Rust |
| 4 | `python2rust check rust/ --deps-from Cargo.toml --json` | `cargo.status: "ok"`, exit 0 |
| 5 | repeat 3-4 | `errors` never rises; revert an edit that raises it |
| 6 | hand `needs_review` todos to a human or stronger model | reviewer signs off |

## One todo, end to end

A todo gives you everything needed:

- `python_snippet` and `file:line`: what the Python does
- `rust_context` and `rust_file:rust_line`: where, and which types and names surround it
- `code`, `kind`, `hint`: why it was not translated (`python2rust explain <code>`)
- `instruction`: the exact task text
- `needs_review`, `review_reason`: whether the result still needs a reviewer after it compiles

Replace the `todo!()` with code that preserves the Python behaviour, keep signatures, add `use` lines
if needed, run `check`. If the compiler reports `unresolved-import`, pass `--deps-from` a Cargo.toml
that has the crates (or add the mapping to the `--config` file and re-translate).

## What needs a human or a stronger model

- every todo with `needs_review: true`
- `todo-by-design` constructs: dynamic attribute access, `**kwargs`/`*args` forwarding, `eval`/`exec`,
  metaclasses, shared mutable state across closures or threads
- security-relevant code (authentication, cryptography, secrets, subprocesses, authorisation checks),
  whatever `review_patterns` in the config flags
- any case where `check` errors persist after two honest attempts

## Never

- edit generated Rust without the Python snippet in front of you, or rewrite whole files
- delete a `todo!()` without replacing it by code
- treat `cargo.status: "skipped"` (no cargo) as success
- call a port finished because it compiles: behaviour is verified by tests, not by `check`

## Parallelising

TODOs in different files are independent: fan them out to several agents, one todo object each, then
run one `check` over the whole output directory. TODOs in the same function are not independent; give
them to one agent.
