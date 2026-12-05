# The "wrong but compiles" corpus

`cargo check` only proves the Rust type-checks. The dangerous translations are the ones that compile,
run, and quietly return a different answer. This corpus is a set of small typed Python functions
chosen because their obvious Rust rendering has exactly that failure mode, together with the outputs
CPython really produces for a range of inputs.

It lives in `tests/data/wrong_but_compiles/`:

- one module per theme (`fib_tuple_swap.py`, `round_half_even.py`, ...), standard library only, no
  import-time effects, each starting with a `Trap:` docstring;
- `cases.json`: `{module: {function: [{"args": [...], "kwargs": {...}, "expected": ...}]}}`.
  `expected` is a JSON value, or `{"raises": "ZeroDivisionError"}` when CPython raises (matched on
  the exact exception class name). The values were computed by running the Python, not written by
  hand. Big integers beyond 64 bits appear as plain JSON integers, so read them with a bignum-aware
  parser.

## The traps

| module | what Python does | the typical wrong Rust |
|---|---|---|
| `fib_tuple_swap` | `a, b = b, a + b` evaluates the whole right side first; `i, xs[i] = 1, 5` assigns left to right | sequential assignments: `a = b; b = a + b` makes fib return 0 or a wrong series |
| `kwargs_dropped` | `*args`, `**kwargs`, keyword-only and positional-only parameters, `first, *rest = xs` | extra arguments silently dropped or reordered; fixed parameter lists |
| `dict_order` | dicts keep insertion order, re-inserting a deleted key moves it to the end, `popitem` is LIFO, `{**a, **b}` order | `HashMap` iteration in arbitrary order; JSON key order changes |
| `unicode_slicing` | `len` and slices count code points; `"ß".upper()` is `"SS"`; combining marks and emoji are several code points | byte offsets: panics on a char boundary, or cuts at a different place |
| `floor_div_mod` | `//` rounds toward minus infinity, `%` takes the divisor's sign, floats raise on `/ 0.0` | `/` and `%` truncate toward zero; floats give `inf` or `NaN` |
| `split_whitespace` | `split()` collapses runs of any whitespace and drops empty fields, `split(" ")` keeps them; `splitlines` knows more separators than `\n` | `split(' ')` for both, or `split_whitespace` where empty fields matter |
| `round_half_even` | `round` is half-to-even on the exact binary value and returns an `int` without `ndigits` | `f64::round` rounds half away from zero and stays a float; `round(2.675, 2)` differs |
| `int_overflow` | ints are unbounded; `&` and `>>` act on infinite two's complement | `i64` wraps or panics past 2**63 - 1; shifts and masks of negatives differ |
| `float_repr` | `str(1e16)` is `1e+16`, `str(100.0)` is `100.0`, `0.1 + 0.2` prints 17 digits | Rust prints `10000000000000000` and `100`, and never writes `e+16` |
| `bool_is_int` | `True + True == 2`, `xs[True]` works, `1` and `True` are one dict key, `str(True)` is `True` | `bool` does not convert to integers; displays as `true` |
| `truthiness` | `s or default`, `a and b` return an operand; empty containers, `0`, `0.0`, `""` are false | a boolean result where a value was expected, or a type error |
| `negative_index` | `xs[-1]` is the last item, slices clamp, `xs[-0:]` is the whole list | panic or unsigned underflow; `tail(xs, 0)` returning everything is lost |
| `sorted_stability` | `sorted`, `min` and `max` are stable and key-based; `reverse=True` keeps tie order | unstable sort; `reversed(sorted(...))` reorders ties |
| `str_repeat_negative` | `s * n` and `xs * n` are empty for `n <= 0` | `str::repeat` needs an unsigned count, so a negative one underflows or panics |
| `chained_comparison` | `a < b < c` is `a < b and b < c`, middle evaluated once, short-circuits | `(a < b) < c`: a bool compared to a number |
| `mutation_aliasing` | defaults are evaluated once, `ys = xs` shares, `[[0]*n]*2` shares rows, closures bind late, loop variables outlive the loop | clones on assignment, a fresh default per call, a different closure capture |
| `exception_kinds` | `ZeroDivisionError`, `ValueError`, `KeyError`, `IndexError`, `OverflowError`, `StopIteration` where Rust gives `inf`, `NaN`, `-1` or a panic | a different value or a differently-typed failure |
| `none_handling` | `x or d` replaces `0` as well as `None`, `f"{None}"` is `None`, `d.get(k, 0)` returns a stored `None` | `unwrap_or` (keeps `0`), `"null"`, or the default instead of `None` |

## Running it

```
uv run pytest tests/test_wrong_but_compiles.py
```

The tests do three things:

1. **Self-check.** Every module imports under plain CPython with only the standard library, every
   public function has cases and every case names a real function, and re-running the Python on
   the cases reproduces `expected`. Modules are loaded under private names without touching
   `sys.modules`, so the corpus cannot rot and does not leak between tests.
2. **Translate smoke test.** `python2rust translate tests/data/wrong_but_compiles --json` must
   finish with exit 0 or 1, one valid JSON document, and no `internal_error` for any file.
3. **Equivalence hook.** When the real core is installed, one placeholder test per module is
   registered as an expected failure ("equiv rung pending"); it is skipped with the bundled stub.

To add a case, add the function to a module, list inputs in `cases.json`, and compute `expected` by
running the function (do not type it by hand). Keep functions small and typed, and put the reason
for the trap in the module docstring.

## How it is used

- **`verify --level equiv`** (the rung that runs the Rust next to the Python on the same inputs)
  reads these cases as its oracle: call the translated function with `args` and `kwargs`, compare
  with `expected`, and for `{"raises": ...}` expect the equivalent Rust error rather than a value.
  A function that compiles and passes `check`, `clippy` and `test` but fails here is exactly the
  case this corpus exists for.
- **`eval --baseline py2many`** compares python2rust with py2many on a corpus. Pointing it at this
  directory gives the honest version of that comparison: the share of functions that merely compile
  says little, the share that also pass their cases says a lot.
