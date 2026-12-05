# What python2rust takes from py2many

py2many 0.9 (MIT, see `NOTICE`) is the closest prior art: a Python-to-Rust transpiler whose Rust backend (`pyrs/`) shares a
generic front end (`py2many/`). This note records what its analyses compute, what they get wrong, how we reimplement
each one, the bugs we must not inherit, and the ideas worth keeping. Nothing here copies py2many code; the algorithm
sketches are written for our own typed IR. IR names (`Function`, `Block`, `Assign`, ...) are illustrative, so adapt them
to the core package.

"Verified" means I ran py2many 0.9 (Python 3.14, rustc 1.100, CPython 3.15) on a small input and read its output. The
inputs are in `tests/data/py2many_cases/bug_repros/`, each a plain Python program that passes under CPython and states
what py2many does to it. "Read" means found by reading the source only.

Data produced by this mining: `src/python2rust/data/py2many_builtins.toml` (builtin/method/operator map),
`tests/data/py2many_cases/` (py2many's 73 test programs as input, 39 reference outputs, `manifest.json`), and
`tools/mine_py2many.py` (regenerates both from an unpacked py2many tree).

## 1. The analyses, one by one

py2many stores every result as an ad-hoc attribute on the Python `ast` nodes (`node.scopes`, `node.annotation`,
`fn.mutable_vars`, ...) and runs the passes in a fixed order, twice. Our IR keeps results in side tables keyed by binding
id instead, so the order is explicit and nothing is mutated in place.

### mutability_transformer.py (92 lines): which variables need `let mut`

**Computes.** For each function, a count of "writes" per variable name. A name is mutable when its count is above one.
Writes are the targets of `=`, `+=` and annotated assignment, `del x[i]` (counted twice), a call to `.append`, and a
name passed to a function whose matching parameter is itself in `mutable_vars`.
**Why we need it.** Rust rejects mutation of an immutable binding and warns on needless `mut`. We also need the same fact
for parameters (`mut n: i64`, `&mut Vec<T>`).
**What it gets wrong (verified).** A parameter assigned once (`n -= 1`) counts one, so no `mut`. A list parameter written
as `xs[0] = 5` gets no `&mut`. `ys.sort()` and `ys.extend(...)` are not recognised, only `append`. Two single
assignments in an `if`/`else` give count two, but py2many then emits bare `v = 1;` and `v = 2;` and never declares `v`.
**What it gets wrong (read).** `visit_FunctionDef` resets the shared counter and never restores it, so a nested def wipes
the outer function's counts. Counting is by name, not binding, so shadowing merges. A `for` target, `with ... as` and
walrus are never counted. The callee lookup only works if the callee was visited first. Tuple targets are visited twice
and `is_mutable(get_id(target))` gets `None` for them.

**Algorithm (ours).** Run after name resolution, so every `Local` and `Param` has a unique `BindingId`.
1. Walk each `Function` body once, collecting for each binding: `inits` (the first write on a path) and `rebinds` (any
   later write: `Assign`, `AugAssign`, loop target on re-entry, walrus).
2. Mark `needs_mut` when the binding has a rebind on some path, or it is the receiver of a mutating method (table:
   `list.append/extend/insert/pop/remove/clear/sort/reverse`, `dict.update/pop/setdefault/clear/popitem`, `set.add/remove/
   discard/update/clear`), or the base of a subscript or attribute store or `del`, or it is captured by a closure that
   writes it.
3. Branch-assigned variables: run a definite-assignment pass. A variable written exactly once on every path needs a
   deferred `let v;` and no `mut`; only more than one write on a single path needs `mut`.
4. Parameters: infer a passing mode from the same facts. Never written gives `&T`; written or mutated gives `&mut T`;
   moved into a return value or stored gives owned `T`.
5. Calls: a fact "callee mutates parameter k" propagates to the argument binding. Compute it as a fixpoint over the call
   graph (strongly connected components for recursion) instead of in source order.

### scope.py (110 lines): finding the definition of a name

**Computes.** Attaches to every node a `scopes` list (the enclosing Module, ClassDef, FunctionDef, Lambda, For, If, With)
and a `find(name)` that scans those scopes from the inside out for a variable list (`vars`, `body_vars`, `orelse_vars`).
**Why we need it.** Every later pass needs "which declaration does this name refer to", for `let` versus assignment,
closure capture and type lookup.
**What it gets wrong.** It models C-style block scoping, but Python has function scope: a variable first assigned inside an
`if` is visible after it. py2many patches this with `body_vars`/`orelse_vars` for `if` only. Verified: `AsyncFunctionDef`
is not a scope, so locals of an `async def` look module-level and become `pub const`. Read: `while`, `try` and
comprehensions are not scopes, `nonlocal` is unhandled, `find` is flow-insensitive, and `ScopeMixin.scopes` is a class
attribute shared by every instance.

**Algorithm (ours).** Two passes over the parsed module.
1. Declare: for each function, class and module scope, collect every name bound by assignment, loop target, `with`, `import`,
   `def`/`class`, exception target and walrus, skipping nested function, class, lambda and comprehension bodies
   (they get their own scope). Respect `global x` and `nonlocal x` by recording the binding in the outer scope.
2. Resolve: for each `Name` load or store, look up local, then enclosing function scopes (skipping class scopes), then
   module, then builtins. Emit `Name(binding_id)`. A name read before any write in the same function is `UnboundLocal`;
   report it instead of guessing.
3. Rename colliding bindings (`x`, `x`) to `x`, `x_1` only at codegen, never in the IR.

### declaration_extractor.py (135 lines): struct fields from a class

**Computes.** For a `ClassDef`, the field list: annotated class-body members (dataclass style), `self.x = ...` assignments
in methods, and class-level assignments (enum members). A field assigned from a method parameter takes the parameter's
annotation.
**Why we need it.** Out of P0/P1 scope, but it becomes `struct` fields (dataclasses, plain classes with `__init__`) and
enum members.
**What it gets wrong (read).** The parameter-to-field link is keyed by parameter name across all methods, so two methods
whose parameters share a name but not a type collide and the first wins. The first `self.x = ...` fixes the field type
even if later assignments disagree. A field with no type becomes a generic `ST0`, `ST1` placeholder instead of an error.
The dataclass path also deletes the annotated members from the class body as a side effect of extraction.

**Algorithm (ours).** Field table per class: (1) declared annotation if present; (2) else the annotation of the
`__init__` parameter assigned to it, matched by data flow `self.f = p` in `__init__` only; (3) else the inferred type of a
literal initialiser; (4) else a hard error naming the field. Fields assigned in other methods must already be in the
table, otherwise error. Enum members come from class-level assignments of an `Enum` subclass, in source order.

### analysis.py (176 lines): variable usage, void functions, imports

**Computes.** Small helpers: `is_void_function` (no value-returning `return` and no return annotation), `is_global`,
`is_mutable` (looks a name up in the enclosing functions' `mutable_vars`), `is_generator_function`, a list of
`IGNORED_MODULE_SET` imports (typing, math, sys, os, asyncio, enum, dataclasses, ...) that produce no Rust, and
transformers that record defined functions and imports per scope. It has no capture analysis at all.
**Why we need it.** Void detection decides `-> ()`. Closure captures decide whether a nested def becomes a closure, a
lifted function or an error.
**What it gets wrong.** `ReturnFinder` descends into nested defs, so a nested `return x` makes the outer function non-void
(read). Dropping `os`, `sys` and `math` imports wholesale means `os.path.join` and `sys.stdout.write` have no
resolution (the corpus case `stdio.py` carries a FIXME about it). Closures work in py2many only where Rust syntax happens
to capture implicitly: verified that a `lambda` becomes a working `|x| x + k`, but a nested `def` becomes a `pub fn`
inside the function body that cannot see the outer variable, and `global n` becomes the comment `//global n`.

**Algorithm (ours), captured variables.** After name resolution, for each nested `Function` or `Lambda`:
1. `free = {bindings used inside} - {bindings owned by it}`, resolved through the scope chain. `nonlocal` and `global`
   names are free by declaration.
2. Classify each free binding: read only gives a shared borrow; written or mutated (per the mutability pass) gives a mutable
   borrow; the closure escapes (returned, stored in a field or collection, passed to a thread) gives `move`, cloning
   `Copy` values and rejecting others unless `Clone`.
3. Emit by shape. No free variables: lift to a module-level function named `outer__inner`. Free variables, called only
   locally and not recursive: a Rust closure `let inner = |x: i64| -> i64 { x + cnt };`. Recursive or free variables with
   mutable capture that also escape: lift and pass the captures as explicit parameters (`&mut` where mutated).
4. `global n` with writes: a `static mut` is unsafe; map it to a module-level `thread_local!`/`Cell`, or reject in P0.

### nesting_transformer.py (42 lines): indentation level

**Computes.** Sets `node.level` on function, class, `if`, `while`, `for` and assignment nodes, for targets where indentation
is syntax (Nim, Python-like backends).
**Why we need it.** We do not. Rust uses braces and we run rustfmt (or an equivalent printer). Do not port it.
**What it gets wrong.** Nothing notable; it is simply irrelevant to a brace language.
**Algorithm.** None. Emit through a pretty-printer that tracks its own indent.

### raises_transformer.py (37 lines): which functions can raise

**Computes.** Sets `fn.raises = True` when the body contains an `assert` or calls a function already marked `raises`.
**Why we need it.** To decide between a panicking function and a `Result`-returning one, and to report totality to callers.
**What it gets wrong (read).** It ignores `raise` statements entirely, so only `assert` counts. It makes one pass in source
order, so a callee defined later is missed and recursion is never resolved. A raise that an enclosing `try` handles still
marks the function. It cannot see operations that raise implicitly (indexing, `int()`, division, dict lookup).

**Algorithm (ours).** Per `Function`, compute `raises: set[ExcType]`.
1. Direct sources: `raise E(...)` gives `E`; `assert` gives `AssertionError`; implicit sources by operator and type
   (list index `IndexError`, dict index `KeyError`, `//` and `%` `ZeroDivisionError`, `int(str)` `ValueError`).
2. Propagate along the call graph to a fixpoint (SCC for recursion): `raises(f) |= raises(g) - handled_at_call_site`.
3. Subtract exceptions caught by an enclosing handler in the same function.
4. P0/P1 (no `try`): any non-empty set means "may panic with message". Later phases turn a non-empty set into
   `Result<T, PyErr>` only if some caller handles it.

### annotation_transformer.py (55 lines): marking nodes that are annotations

**Computes.** Sets `is_annotation = True` on the nodes inside argument and return annotations so the code generator can tell
`Dict[str, int]` (a type) from a subscript expression, which would otherwise print as `HashMap<(str, int)>`.
**Why we need it.** We do not, if types are parsed into their own structure instead of staying as expression nodes.
**What it gets wrong (read).** `visit_AnnAssign` visits `node.target` while the flag is set, not `node.annotation`, so
annotations on annotated assignments are never flagged. The mechanism exists only because types and expressions share one
node class.

**Algorithm (ours).** Parse every annotation straight into a `TypeExpr` (`Name`, `Generic(base, args)`, `Union`, `Optional`,
`Callable`, `Literal`, `Forward(str)`) at the point of parsing. Annotations are never walked as expressions, so no flag pass
is needed.

### rewriters.py (715 lines): the desugaring passes

py2many lowers Python constructs it cannot print directly into simpler Python before code generation. Multi-statement
results are wrapped in a synthetic `if True:` block flagged `rewritten` and flattened later by `UnpackScopeRewriter`. What
each one does, and our take:

| rewriter | what it does | our take |
|---|---|---|
| `InferredAnnAssignRewriter` | turns the first `x = v` into an annotated assignment using the inferred type | not needed: the IR is typed from the start |
| `DropClassGetItemRewriter` | removes `__class_getitem__` | irrelevant |
| `ComplexDestructuringRewriter` | `(a.x, b[0]) = pair` into temporaries then assignments; only inspects the first element | needed. Check every element; bind the RHS to one temp tuple first |
| `RenameTransformer`, `rename()` | renames every `Name`, def and call equal to a string, regardless of scope | do not copy; rename per binding id |
| `WithToBlockTransformer` | `with a as b: body` into `b = a; body`, dropping `__enter__`/`__exit__` | do not copy. Lower to a scope with `Drop`, or reject; silently leaking handles is wrong |
| `PythonMainRewriter` | `if __name__ == "__main__":` into `main()`; renames a user `main` to `main_func`; matches only that exact comparison | needed, with unique renaming and `-> Result<(), E>` only if the body can raise |
| `FStringJoinRewriter` | f-string into `"".join([str(v), ...])`; drops format specs and conversions | replace with `format!` plus spec translation (see the `format` entries in the TOML) |
| `DocStringToCommentRewriter` | docstrings into comments | emit `///` and `//!` doc comments |
| `PrintBoolRewriter` | `print(flag)` into `'True' if flag else 'False'`, single argument only | replace by type-directed `print` formatting (`PyStr`) |
| `StrStrRewriter` | `a in b` with two strs into `b.contains(a)` | needed, type-directed; keep as a table entry |
| `IgnoredAssignRewriter` | drops `_` in `_, x = (1, 2)` by deleting list elements while indexing a stale name list | needed; rebuild the list rather than delete in place |
| `UnpackScopeRewriter` | flattens the synthetic `if True:` blocks | not needed: make `Block` an expression in the IR |
| `LoopElseRewriter` | `for/while ... else` using a fixed variable `has_break` set before `break` | needed. See below |
| `SelfMutatingMethodRewriter` | Lean/SMT only: `self.x += 1; return self` into a constructor call | skip; Rust uses `&mut self` |
| `CheckerBlockRemover` | strips `if CHECKER.pre:` verification blocks | skip |

**Loop-else algorithm (ours).** Give each loop with an `else` a fresh label and a fresh flag name from a counter (not a
fixed name, so nested loops and user variables cannot collide). Prefer no flag: wrap the loop in a labeled block,
`'l: { for x in xs { if cond { break 'l; } } else_body }`; the `else` body only runs when the loop ended without
`break`. A `break` that targets this loop becomes `break 'l`. Verified that py2many's version re-declares
`let mut has_break` inside the loop body, so the outer flag never changes and the `else` body runs even after a `break`.

## 2. py2many bugs and limits to avoid

Each is something py2many does that a transpiler for agents must not. "V" is verified by running py2many; "R" is read from
source. The matching inputs are in `tests/data/py2many_cases/bug_repros/`.

1. **Silent parameter drops (V).** `def g(name, **extra)` becomes `g(name)`; `*rest` is dropped too. Reject `*args` and
   `**kwargs` loudly until they are modelled (`HashMap<String, V>` or a struct).
2. **Defaults and keyword calls (V).** A default `b: int = 3` vanishes from the signature, and `f(b=2, a=1)` is emitted as
   `f()` with every argument gone. Resolve keyword arguments to parameter positions at the call site, and fill defaults.
3. **Dotted imports (V).** `import os.path` emits `extern crate os.path;`. `os`, `sys`, `math`, `typing`, `asyncio` imports
   are dropped without trace (R). Resolve each imported name to a mapped entry or fail.
4. **Locals of `async def` become `pub const` (V).** Its scope walk ignores `AsyncFunctionDef`.
5. **Tuple assignment is always a fresh `let` (V).** `a, b = b, a + b` in a loop shadows, so `fib(n)` returns 0 for every `n`
   in compiling Rust. This is a silent wrong answer; use destructuring assignment to existing bindings.
6. **Chained comparisons truncated (V).** `1 < a < 10` becomes `1 < a`. Both `visit_Compare` implementations read only
   `ops[0]` (R).
7. **Wrong operator semantics (V).** `//` maps to `/` and `%` to `%` (truncation, wrong sign for negatives); `~x` emits
   `None(x)`; `a ** b` emits a call to an undefined `pow`; `is` maps to `==`, so `a is b` on equal lists is true. Unary
   `+x` has no table entry (R).
8. **Unknown builtins pass through (V).** `round`, `abs`, `zip`, `sorted`, `chr` are emitted as calls to nonexistent
   functions. An unmapped builtin must be an error.
9. **Dropped arguments of mapped calls (V).** `strip("x")` becomes `trim()`, `split(",", 1)` ignores `maxsplit`,
   `enumerate(xs, 1)` ignores `start`, `print(end="")` still prints a newline. A mapping must check arity and keywords
   exhaustively and fail on any it does not handle.
10. **f-string specs dropped (V).** `f"{x:.2f}"` becomes `x.to_string()`.
11. **Statements mapped to the wrong thing (V).** `del xs[0]` becomes `drop(xs[0])`; `d["k"] = v` on a map is emitted as an
    index assignment, which does not compile for `HashMap`.
12. **Mutability errors (V).** See the mutability section: parameters, list parameters, `.sort()`/`.extend()`, branch
    variables with no declaration.
13. **Closures and `global` (V).** Nested def cannot capture; `global` becomes a comment.
14. **Comprehensions (V).** Only the first `for` and the first `if` survive, so `[a + b for a in xs for b in xs]` references
    an undefined `b`. Dict comprehensions are rejected outright.
15. **Loop-else shadowing (V).** See the rewriter section.
16. **Type mapping (V).** `int` is `i32` and a literal `3000000000` is typed `i32`; every `str` is `&str`, giving signatures
    that return a borrow of a temporary; differing return types are merged into the text `Union[int,i32]` inside the Rust
    signature; `Any` becomes `_`; `i8 + i8` widens the return type to `i16`.
17. **String and name hygiene (V).** A backslash in a string literal is not escaped, so `"a\\b"` becomes the invalid escape
    `\b`. The keyword list has 17 entries and misses `let`, `mod`, `self`, `static`, `crate`, `super`, `dyn`, `box` and
    more (`[keywords]` in the TOML has the full set).
18. **Arbitrary code execution while transpiling (V, benign proof).** `class_for_typename` calls `eval` on text derived from
    the input, including call targets. A source file containing `__import__("builtins").print("X").foo()` printed `X`
    during transpilation. A transpiler for untrusted agent code must never evaluate input text. Worth reporting upstream.
19. **Name-based dispatch (R).** Any variable named `f` gets file-handle mapping (`f.read`, `f.write`, `f.close`), any call
    named `Error` becomes `anyhow::bail!`, any `.parse_args` becomes structopt. Dispatch on resolved symbols and types.
20. **Duplicate table key (R).** `FUNC_DISPATCH_TABLE` lists `io.TextIOWrapper.read` twice; the second silently replaces
    the first, and both handlers return `None`.
21. **Failure mode (V).** On error py2many writes the literal text `FAILED` into the `.rs` file. Output that passes rustfmt is
    not output that compiles or behaves correctly (`xs[-1]` is emitted unchanged). Gate every result on `cargo check`, and
    on running the original and the port against the same inputs.
22. **Analysis ordering and scope (R).** `RaisesTransformer` ignores `raise`; `ReturnFinder` descends into nested defs;
    `is_list` decides whether `.append` becomes `.push` by looking at how the receiver was assigned; `visit_Dict` turns
    `**d2` into a `_` key; `RenameTransformer` renames every identically named `Name` regardless of scope.
23. **Library gaps by design (R).** An external crate that exists only for py2many (`pylib`) is used for `time.time`,
    `random.*`, and file I/O. Do not depend on them; map to `std` or a helper in our own runtime.

## 3. The ten most valuable ideas, ranked

1. **Data-driven dispatch tables with per-entry imports and crates.** py2many's `SMALL_DISPATCH_MAP`, `FUNC_DISPATCH_TABLE`,
   `FUNC_USINGS_MAP` and `MODULE_DISPATCH_TABLE` keep library knowledge out of the visitors. `py2many_builtins.toml` is the
   same idea with arity, types, status and caveats, so it can be tested and diffed.
2. **Desugaring as small passes before code generation.** Each construct that has no direct Rust form (loop-else, main guard,
   destructuring, `with`, f-strings) is lowered separately and testable on its own. Keep the list in section 1; implement
   the lowerings on the IR with `Block` as an expression, which makes py2many's synthetic `if True:` hack unnecessary.
3. **Ownership as an inference output.** `rust_is_reference` and `rust_return_needs_reference` record whether a binding is
   borrowed or owned, and that returning a parameter means cloning. Make it an explicit mode (`&`, `&mut`, owned) per
   parameter, local and return value, computed from usage as in the mutability algorithm.
4. **Per-function `let mut` detection.** Right idea, wrong algorithm; use the write-set and mutating-call table above.
5. **Receiver-mode inference for methods.** `_mutates_self` and `_returns_self` scan a method body to pick `&self` versus
   `&mut self`. A cheap, mostly correct heuristic; extend it with the mutating-method table and with owned `self` for
   consuming methods.
6. **Constant-driven integer typing.** `is_compatible` uses the bit length of a literal to decide whether a narrower
   fixed-width assignment is safe. Generalise to interval analysis: where a value is proven in range, emit the plain
   operator; otherwise call the checked helper (the two `+`/`-`/`*` entries in the TOML).
7. **Self-describing single-file output.** py2many prepends a cargo-script header (`//! ```cargo [dependencies]`) built from
   the `use` paths it emitted, plus a clippy allow-list. For agent workflows this makes each output runnable and checkable
   without a project; derive dependencies from the same `crates` field in our table.
8. **Golden corpus with a format gate.** `tests/cases` paired with `tests/expected` is a cheap regression net; the rustfmt
   parse check is the weakest useful gate. Add `cargo check` and behavioural comparison (the bug repros are asserts that
   run under CPython, so the Rust port can be tested for the same results).
9. **Enum-family mapping.** `IntEnum` to `enum` with discriminants, `str` enums to `strum` derive sets, `IntFlag` to
   `flagset`, `@sealed` classes to enums with accessors. Not P0/P1, but it is a ready map for the first class phase.
10. **Extension mode.** `--extension` wraps translated top-level functions in `#[pyfunction]` and a `#[pymodule]`, with a
    separate type map (`&PyAny`, `PyResult<T>`). That is a direct route to replacing a hot Python function with a Rust one
    importable from Python, which fits the bridge workflow.

## 4. The test corpus

`tests/data/py2many_cases/manifest.json` lists for each of the 73 cases the constructs found by `ast` (async, try, class,
comprehension, walrus, match, lambda, global, generators, and more), the imports, a `plain_p0_p1` flag, the blockers that
made it false, the reference Rust file if one exists, and whether `rustfmt` parses that reference. The flag means "no
class, async, try, with, yield, global, nonlocal, match, walrus, starred, del, raise, decorator, py2many dialect import,
or import outside typing/math/sys". It is a filter, not a promise that our transpiler handles the case.

The `.py2many.rs` files are what py2many produced. They are not verified translations. One of them
(`comment_unsupported`) contains placeholder text from py2many itself. Parsing under `rustfmt` says nothing about
semantics: the same table that fills these files also produces the wrong output in section 2.

`hello-wuffs.py` has no license header and its name suggests an example from Google Wuffs (Apache-2.0); see `NOTICE`.
