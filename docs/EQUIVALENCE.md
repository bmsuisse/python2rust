# Equivalence: "compiles AND gives the same output"

`python2rust verify --level equiv --run-python` is the top rung of the ladder
(`parse < fmt < check < clippy < test < equiv`). It runs the original Python and the compiled Rust on
the same inputs and compares what they return. Compiling proves the types fit; this rung checks that
the behaviour does.

## Security notice

`--level equiv` **executes your Python module** (its top-level code included). That is why it needs
`--run-python`; without the flag the command exits 2 and nothing runs. No other command ever imports,
evaluates or executes the input (`translate`, `todos`, `check`, `coverage`, `explain`, `contract`,
`verify` below `equiv`, ... only parse it with `ast`).

The Python runs in a child process (`src/python2rust/verify/equiv/runner.py`, started as `python -I`) with:

- a per-call timeout (`--equiv-timeout`, default 5 s; the runner is killed and restarted);
- a memory limit (`--equiv-memory`, default 1024 MiB): `RLIMIT_AS` where the platform honours it,
  otherwise the parent watches the child's resident memory and kills it;
- a scrubbed environment (only `PATH`; no tokens, keys or proxies), cwd = a scratch directory;
- no network (best effort: the `socket` module is patched inside the runner), stdin replaced by
  `/dev/null`, stdout redirected so user prints cannot corrupt the protocol.

This is containment against accidents, not a security boundary against hostile code. Only run it on
code you trust. `verify/equiv/runner.py` is the only module allowed to load user code; `tests/test_no_exec.py`
lists it explicitly and checks that nothing imports it.

## What is compared

For every function that reached `cargo check` and has a JSON-able signature (`str`, `int`, `float`,
`bool`, `None`, `list`, `dict[str, V]`, `tuple`, `Optional`) and no I/O, both sides run on:

1. doctest examples (call arguments read with `ast.literal_eval`, never `eval`),
2. `assert f(<literals>) == ...` cases of sibling test files (`test_<module>.py`, `<module>_test.py`,
   `tests/`),
3. generated inputs from the annotations: edge values (0, -1, large ints, `''`, emoji and CJK text,
   empty and nested containers, `None` for `Optional`, NaN/inf for floats) and seeded random values,
   `--equiv-inputs N` of them (default 50). With the optional extra `python2rust[equiv]`
   (Hypothesis) the search uses strategies built from the parsed annotations (the user module is never
   imported by the CLI), and failures are minimised by Hypothesis; without it a small built-in shrinker
   does the same job (ints toward 0, shorter strings and lists, fewer dict keys),
4. a few ints outside `i64` (`i64::MAX + 1`, ...) as overflow probes.

The Rust side is a generated harness binary in the scratch crate: JSON lines in, JSON lines out,
`catch_unwind` turns a panic into `{"err": "panic"}`. The parameter and return types come from the
generated Rust signature (`String`, `&str`, `i64`..., `f64`, `bool`, `()`, `Vec<T>`, `&[T]`,
`IndexMap`/`HashMap`/`BTreeMap<String, V>`, `Option<T>`, tuples, `Result<T, E>`) and must match the
Python annotations.

Functions that cannot be tested are `equiv: not-applicable` with the reason (async, I/O or
non-deterministic calls, `*args`/`**kwargs`, keyword-only parameters, non-JSON types, generics, methods,
no Rust function, `todo!()`, ...). They are **never** reported as passed.

### Verdicts

| `equiv` | meaning |
|---|---|
| `passed` | same output on every input, by rules only |
| `passed-judged` | only a judge says the differences are presentation (see below) |
| `failed` | a real difference; `equiv_counterexample` has `{args, python, rust, diff, shrunk}` |
| `needs-judgement` | the outputs differ only in presentation and nobody ruled on it |
| `not-applicable` | could not be tested; `equiv_reason` says why |

Exit codes: any `failed` is exit 4 (does not verify); `needs-judgement` is exit 1; `passed-judged` is
exit 1 unless `--accept-judged`; `not-applicable` does not change the exit code but is listed.

The headline has two numbers that are never mixed: `equivalent_by_rules` (passed without any judge) and
`functionally_equivalent` (rules plus judged passes). Neither is `functions_check_clean`.

### Compare modes (`--compare`)

- `strict`: byte equality of the serialised outputs (key order, `1` vs `1.0`, whitespace). No profile,
  no judge. For wire formats and parsers.
- `functional` (default): canonical JSON comparison, then the project profile, then the optional judge.
  Ints are exact; floats are exact for finite values unless the profile sets a tolerance; NaN equals
  NaN and infinities must match in sign; strings are exact (Unicode, no normalisation); dict key order
  counts (an ordered mapping is the Python contract); exceptions are compared by kind (the Python class
  or one of its bases against the Rust `Err` variant name, through a small table you can extend); a
  result against an exception is always a difference.
- `canonical`: `functional` without the judge.

A difference is **hard** (value, length, key set, null, type, result-vs-exception, a reordered list,
a string that differs by a letter, digit, sign, point or punctuation mark: the functions differ,
`failed`, no judge asked) or **soft** (a string that differs only in whitespace, Unicode form or JSON
layout, or a dict whose keys come in another order: judge candidate or `needs-judgement`). Anything a
judge could be talked into calling "presentation" is therefore decided by the rules first; use the
profile's `regex` / `whitespace` / `ignore_keys` normalisers for noise such as timestamps. A Python int outside `i64` that makes the outputs differ is reported
as overflow **drift** (`equiv_drift`, counted in `equiv_drift_findings`), not as noise and not as
silently equal. `bigint` in the profile chooses how it counts: `"fail"` (the default) fails a function
whose outputs differ because of an int outside `i64` and only lists inputs Rust cannot represent at all;
`"report"` only lists both; `"strict"` fails on both. Boundary values (0, -1, the i32 and i64 limits and
one past them) are always among the generated inputs. `python2rust init` writes `bigint = "fail"` too (the default is never silently relaxed): the
core's checked arithmetic (`x + 1`) panics beyond `i64` where Python returns a bigger int, so such a
function fails until a human sets `[equivalence] bigint = "report"` in `python2rust.toml`. The failure
text says so; `--no-equiv` is not the remedy. `-0.0` and `0.0` differ, and a Rust error kind
named `Exception` stands only for a Python exception that is `Exception` itself.

### Profile (`[equivalence]` in the project TOML, passed with `--config`)

```toml
[equivalence]
ignore_keys = ["id", "created_at"]          # dropped at any depth before comparing
set_order = ["tags"]                        # compare these functions' lists as multisets (true = all)
float_tolerance = { rel = 1e-9, abs = 1e-12 }
error_text_ignore = true                    # default: only the error kind must match
whitespace = false                          # collapse whitespace runs in strings
dict_order = true                           # key order of dict outputs matters (default)
bigint = "fail"                             # or "report" / "strict"
regex = [                                   # applied to every string on both sides
  { pattern = '\d{4}-\d\d-\d\dT[\d:.]+Z', replace = "<ts>" },
  { pattern = '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', replace = "<uuid>" },
]

[equivalence.error_kinds]                   # Python exception -> extra Rust kinds that mean it
ValueError = ["BadInput"]
```

The core's `load_config` never sees this table; the CLI reads it (like `[patch_gate]`).

## The judge

Only pairs the rules could not settle are ever judged, and only when you configure a backend
(`--agent cmd|anthropic|openai|azure`, `--agent-cmd`, `--model`, `--base-url`, `--openai-api`,
`--verbose`; same backends as `port`). With no backend (the default) or `--no-judge`, nothing is sent:
those pairs are `needs-judgement`, and the document lists exactly what *would* be sent
(`equiv.judge.would_send`: function, case, both outputs, diff).

Guard rails:

- the judge sees the function's Python source, optionally its Rust source, the input case, both outputs
  and the diff, nothing else; temperature 0; the prompt is versioned in `prompts/judge_v2.md`
  (`PROMPT_VERSION`);
- everything it is shown is untrusted text and is treated that way: Rust comments and doc comments
  (found with a strict Rust lexer, so a `//` inside a string survives) are removed before anything
  is sent, and Rust that cannot be tokenised is withheld; code fences in any field are neutralised;
  every field sits between `<<<TOKEN:name>>>` and `<<<END TOKEN:name>>>` markers whose random
  per-call token occurs nowhere in the data, so a value cannot forge or close a block;
- a conservative rubric: any numeric, sign, length, element-set, element-type or nullability difference
  or an exception-vs-result mismatch is `different`; only presentation differences can be `same`;
  `unsure`, ill-formed or non-JSON answers count as `different`;
- a judged `same` must be confirmed by a second, independently phrased call with the outputs swapped;
  two calls that disagree are not `same`;
- results are cached on disk, outside the project, in the per-user cache directory
  (`$XDG_CACHE_HOME/python2rust/judge/`, else `~/.cache/python2rust/judge/`), keyed by a hash of the
  Python source, the Rust source (comments and layout ignored), the arguments, both outputs, the
  profile, the prompt version, the backend and the model. Every entry carries an HMAC under a
  per-machine secret that is not in the project (`$XDG_CACHE_HOME/python2rust/secret`, mode 0600), so an
  entry edited by hand, copied from another machine or moved to another key is ignored and the pair
  is judged again. A cached `same` is trusted for seven days only, and `apply` never trusts one: it
  asks again with the double call (a judged result in the `apply` document always has
  `cached: false`). The cache saves calls; it is never the reason a fix is accepted;
- `--judge-budget N` (default 20) bounds the calls. A function with many soft differences has its
  simplest representatives per kind of difference judged, not every case;
- judged passes are `passed-judged`, listed with the judge's reasons under `judged`, never counted as
  `passed`;
- `--spot-check N` re-judges N random judged passes (seeded) with a third prompt and reports the
  disagreement rate as `spot_check.estimated_false_pass_rate`.

## Models

For pydantic `BaseModel` and `@dataclass` classes the runner builds the instance from a JSON payload
(`model_validate` + `model_dump(mode="json")` for pydantic) and the Rust struct does
`serde_json::from_value` + `to_value`. Payloads: valid ones built from the annotations, one with every
default omitted, and invalid ones (missing field, wrong type, extra field). Both sides must make the
same accept/reject decision and produce the same output. If pydantic is not importable in the runner,
or the Rust struct lacks `Serialize`/`Deserialize`, the model is `not-applicable` with that reason.

## `apply`

`apply` compares the patched function with the Python whenever that is applicable: a pure
module-level function with a JSON-able signature (the same rule as `verify --level equiv`). Running
the Python needs consent, so the outcome depends on `--run-python`:

| situation | result |
|---|---|
| not applicable (I/O, async, method, non-JSON parameters, module-level code) | accepted at check+tests; `equiv.status: not-applicable` with the reason |
| applicable, no `--run-python` | `unverified` (exit 1): stored, not accepted. Pass `--run-python`, or `--no-equiv` |
| applicable, `--no-equiv` | accepted at check+tests; `equiv.status: opted-out`; `verified_level` is `check+tests, not equivalence`; the patch metadata records it |
| `--run-python`, `passed` | accepted |
| `--run-python`, `passed-judged`, plain function | `unverified` (exit 1) unless a human allowed judged passes: `--accept-judged`, or `accept_judged = true` under `[equivalence]` in `python2rust.toml` (edited by the user; no tool writes it). Then accepted, reported as `passed-judged` (never `passed`), `equiv.judged_accepted_by` is `accept-judged` and `verified_level` says `(judged)` |
| `--run-python`, `passed-judged`, TODO flagged `needs_review` | `unverified` unless `--ack-review TODO_ID` (`judged_accepted_by: ack-review`). `--accept-judged` does not lift this |
| `failed` (two judge calls that disagree are `failed`) | rejected, exit 4, nothing stored |
| `needs-judgement`, or the comparison could not run (the Python would not load, the harness did not build) | `unverified` |

`--require-equiv` is the old name of the default and changes nothing; it cannot be combined with
`--no-equiv`, nor can `--run-python`. The document's `equiv.decision` is `accepted`, `failed` or
`unverified` in every row. `apply` also runs every translated test that lives in the module or uses its
functions (in project mode, across the whole import component); a test that reaches another open
TODO is listed as `skipped-todo` in `verification.tests`, counted as neither passed nor failed.
