#!/usr/bin/env python3
"""Re-mine py2many into python2rust data files.

    python3 tools/mine_py2many.py PATH/TO/py2many-X.Y [--out REPO_ROOT]
                                  [--no-rustfmt]

Requires Python 3.11+ (tomllib) and optionally rustfmt. Stdlib only; never imports or
executes py2many code. What it does:

1. Parses py2many's Rust backend tables with `ast` (pyrs/plugins.py,
   pyrs/transpiler.py, pyrs/inference.py, pyrs/clike.py, py2many/clike.py) and
   records, for every table key, what py2many emits ("facts").
2. Merges those facts with the curated review in CURATED below (our judgement of
   which mappings are faithful to Python semantics, which are naive, and what
   replaces them) and writes src/python2rust/data/py2many_builtins.toml.
   py2many keys that the curated review does not claim are written out as
   `status = "unreviewed"` stubs, so a newer py2many shows up as a diff to review.
3. Copies tests/cases/*.py to tests/data/py2many_cases/ (INPUT Python), copies
   tests/expected/*.rs next to them as <name>.py2many.rs (REFERENCE ONLY), runs
   rustfmt as a parse test on each reference, and writes manifest.json.
4. Validates: the TOML parses (tomllib), every helper named by an entry is in the
   helper catalog, every Rust template is syntactically valid (rustfmt, after
   placeholder substitution), and NOTICE contains py2many's LICENSE verbatim.

Template placeholders in `rust` fields: $0..$9 positional arguments, $self the
receiver, $args all arguments comma-joined, $T the element/target type, and any
other $name (for example $key, $default) a keyword argument or generated name.
`$` was chosen because Rust format strings already use braces.

Entries whose `origin` is "original" are NOT derived from py2many: py2many has no
mapping for them and the entry records our own recommendation.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import keyword
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DEFAULT_OUT = HERE.parent
SCHEMA_VERSION = 1

# ---------------------------------------------------------------------------
# 1. Extraction of py2many's tables (facts)
# ---------------------------------------------------------------------------


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _assigned(tree: ast.Module, name: str) -> ast.expr | None:
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == name:
                    return node.value
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == name
        ):
            return node.value
    return None


def _dotted(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Attribute):
        base = _dotted(node.value)
        return f"{base}.{node.attr}" if base else None
    return None


def _render(expr: ast.expr) -> str:
    """Render the Rust text a lambda produces with vargs[N] shown as $N."""
    if isinstance(expr, ast.Constant):
        return str(expr.value)
    if isinstance(expr, ast.JoinedStr):
        out = []
        for part in expr.values:
            if isinstance(part, ast.Constant):
                out.append(str(part.value))
            elif isinstance(part, ast.FormattedValue):
                v = part.value
                if (
                    isinstance(v, ast.Subscript)
                    and isinstance(v.value, ast.Name)
                    and v.value.id == "vargs"
                    and isinstance(v.slice, ast.Constant)
                ):
                    out.append(f"${v.slice.value}")
                else:
                    out.append("$?")
        return "".join(out)
    if isinstance(expr, ast.IfExp):
        return f"{_render(expr.body)}  [no args: {_render(expr.orelse)}]"
    return f"<{ast.unparse(expr)}>"


def _handler(value: ast.expr) -> str:
    """Name of the handler a table value points at, or its rendered lambda."""
    if isinstance(value, ast.Lambda):
        return _render(value.body)
    if isinstance(value, ast.Attribute):
        return f"<handler {_dotted(value)}>"
    if isinstance(value, ast.Call) and _dotted(value.func) == "functools.partial":
        return f"<handler {_dotted(value.args[0])}>"
    return f"<{ast.unparse(value)}>"


def _dict_items(value: ast.expr | None) -> Iterator[tuple[ast.expr, ast.expr]]:
    if isinstance(value, ast.Dict):
        for k, v in zip(value.keys, value.values, strict=True):
            if k is not None:  # `**spread` entries have no key
                yield k, v


def _literal(tree: ast.Module, name: str) -> Any:
    """`ast.literal_eval` of the module-level assignment `name`."""
    node = _assigned(tree, name)
    if node is None:
        raise SystemExit(f"py2many table {name} not found; this py2many version is unsupported")
    return ast.literal_eval(node)


def extract(src: Path) -> dict:
    """Parse py2many's rust tables. Returns a dict of facts keyed by table."""
    facts: dict = {
        "version": "unknown",
        "small": {},
        "dispatch": {},
        "func": {},
        "usings": {},
        "module_dispatch": {},
        "str_method": {},
        "char_pred": {},
        "symbol": {},
        "type": {},
        "container": {},
        "keywords": [],
        "width_rank": {},
    }
    ver = src / "py2many" / "version.py"
    if ver.exists():
        m = re.search(r"__version__\s*=\s*['\"]([^'\"]+)", ver.read_text())
        if m:
            facts["version"] = m.group(1)

    plugins = _parse(src / "pyrs" / "plugins.py")
    for k, v in _dict_items(_assigned(plugins, "SMALL_DISPATCH_MAP")):
        if k is None:  # `**FIXED_SIZE_INT_MAP`
            for w in ("i8", "i16", "i32", "i64", "u8", "u16", "u32", "u64"):
                facts["small"][w] = f"$0 as {w}  [no args: 0 for i32]"
            continue
        facts["small"][_dotted(k)] = _handler(v)
    for k, v in _dict_items(_assigned(plugins, "DISPATCH_MAP")):
        facts["dispatch"][_dotted(k)] = _handler(v)
    for k, v in _dict_items(_assigned(plugins, "FUNC_DISPATCH_TABLE")):
        handler = v.elts[0] if isinstance(v, ast.Tuple) else v
        facts["func"][_dotted(k)] = _handler(handler)
    for name in ("FUNC_USINGS_MAP", "SMALL_USINGS_MAP"):
        for k, v in _dict_items(_assigned(plugins, name)):
            facts["usings"][_dotted(k)] = ast.literal_eval(v)
    for k, v in _dict_items(_assigned(plugins, "MODULE_DISPATCH_TABLE")):
        facts["module_dispatch"][_dotted(k)] = ast.literal_eval(v)

    tr = _parse(src / "pyrs" / "transpiler.py")
    facts["str_method"] = {k: v for k, v in _literal(tr, "_STR_METHODS").items()}
    facts["char_pred"] = _literal(tr, "_CHAR_PREDICATE")

    ck = _parse(src / "py2many" / "clike.py")
    for k, v in _dict_items(_assigned(ck, "symbols")):
        facts["symbol"][(_dotted(k) or "").removeprefix("ast.")] = ast.literal_eval(v)

    inf = _parse(src / "pyrs" / "inference.py")
    for k, v in _dict_items(_assigned(inf, "RUST_TYPE_MAP")):
        facts["type"][_dotted(k)] = ast.literal_eval(v)
    for k, v in _dict_items(_assigned(inf, "RUST_CONTAINER_TYPE_MAP")):
        facts["container"][_dotted(k)] = ast.literal_eval(v)
    facts["width_rank"] = _literal(inf, "RUST_WIDTH_RANK")

    rc = _parse(src / "pyrs" / "clike.py")
    kw = _assigned(rc, "RUST_KEYWORDS")
    if isinstance(kw, ast.Call) and kw.args:
        facts["keywords"] = ast.literal_eval(kw.args[0])
    return facts


FACT_SOURCES = {
    "small": "pyrs/plugins.py:SMALL_DISPATCH_MAP",
    "dispatch": "pyrs/plugins.py:DISPATCH_MAP",
    "func": "pyrs/plugins.py:FUNC_DISPATCH_TABLE",
    "str_method": "pyrs/transpiler.py:_STR_METHODS + _visit_str_method",
    "char_pred": "pyrs/transpiler.py:_CHAR_PREDICATE + _visit_str_method",
    "symbol": "py2many/clike.py:symbols",
    "type": "pyrs/inference.py:RUST_TYPE_MAP",
    "container": "pyrs/inference.py:RUST_CONTAINER_TYPE_MAP",
}


def facts_emits(facts: dict, key: tuple[str, str]) -> str | None:
    table, name = key
    if name not in facts.get(table, {}):
        return None
    val = facts[table][name]
    if table == "str_method":
        return f"$self.{val}" if val else "<handled in _visit_str_method>"
    if table == "char_pred":
        return f"!$self.is_empty() && $self.chars().all(|c| c.{val})"
    if table == "symbol":
        return f"$0 {val} $1"
    return val


# ---------------------------------------------------------------------------
# 2. Curated review
# ---------------------------------------------------------------------------

ENTRIES: list[dict] = []

KIND_BY_TABLE = {"small": "function", "dispatch": "function", "func": "function"}


def e(
    python: str,
    rust: str,
    *,
    kind: str = "function",
    types: tuple[str, ...] | list[str] = (),
    arity: str = "",
    status: str = "direct",
    helper: str = "",
    imports: tuple[str, ...] = (),
    crates: tuple[str, ...] = (),
    min_rust: str = "",
    key: tuple[str, str] | None = None,
    emits: str = "",
    notes: str = "",
    source: str = "",
) -> None:
    ENTRIES.append(
        dict(
            python=python,
            kind=kind,
            types=list(types),
            arity=arity,
            rust=rust,
            status=status,
            helper=helper,
            imports=list(imports),
            crates=list(crates),
            min_rust=min_rust,
            key=key,
            emits=emits,
            notes=notes,
            source=source,
        )
    )


NRH = "needs-runtime-helper"
FIXED = "corrected"  # py2many maps it, but its mapping was wrong; this is the fix

INDEXMAP = ("indexmap",)

# --- builtin functions -----------------------------------------------------

# len
e(
    "len",
    "p2r::str_len($0)",
    types=["str"],
    arity="1",
    status=NRH,
    helper="str_len",
    key=("small", "len"),
    notes="Python len(str) counts code points. Rust str::len counts UTF-8 bytes "
    '(verified: "héllo".len() == 6, Python gives 5) and py2many also casts to '
    "i32. Inline equivalent: $0.chars().count() as i64 (O(n)); the helper can add "
    "an ASCII fast path.",
)
e(
    "len",
    "$0.len() as i64",
    types=["list", "dict", "set", "bytes"],
    arity="1",
    status=FIXED,
    key=("small", "len"),
    notes="Same call as py2many but i64 instead of i32 (i32 truncates past 2^31 "
    "elements). Tuple len is a compile-time constant.",
)

# str()
e(
    "str",
    "$0.to_string()",
    types=["int"],
    arity="1",
    status=FIXED,
    key=("small", "str"),
    notes="py2many emits `&$0.to_string()`, a borrow of a temporary: it cannot be "
    "returned or stored (verified: `-> &str { &x.to_string() }` is emitted for "
    "str(x)). Always produce an owned String.",
)
e(
    "str",
    "p2r::float_repr($0)",
    types=["float"],
    arity="1",
    status=NRH,
    helper="float_repr",
    key=("small", "str"),
    notes="Rust Display prints 1.0 as `1` and 1e16 as `10000000000000000` (verified); "
    "Python prints `1.0` and `1e+16`. Needs the shortest-repr algorithm with "
    "Python's exponent thresholds (repr switches to exponent form at 1e16 and "
    "below 1e-4). nan/inf print as `nan`/`inf`.",
)
e(
    "str",
    '(if $0 { "True" } else { "False" }).to_string()',
    types=["bool"],
    arity="1",
    status=FIXED,
    key=("small", "str"),
    notes="Display of a Rust bool is `true`/`false`; Python is `True`/`False`.",
)
e(
    "str",
    "$0.to_string()",
    types=["str"],
    arity="1",
    key=("small", "str"),
    notes="Identity on str; clone into an owned String.",
)
e(
    "str",
    "p2r::py_repr(&$0)",
    types=["list", "dict", "set", "tuple", "None", "Optional"],
    arity="1",
    status=NRH,
    helper="py_repr",
    key=("small", "str"),
    notes="Containers print Python-style: `[1, 2]`, `{'a': 1}`, `(1, 2)`, `None`; str "
    "elements are shown with repr quoting, not Rust Debug escaping.",
)
e(
    "str",
    "String::new()",
    types=[],
    arity="0",
    key=("small", "str"),
    emits='""',
    notes="py2many emits a &'static str literal here.",
)

# int()
e(
    "int",
    "p2r::int_from_str($0)",
    types=["str"],
    arity="1",
    status=NRH,
    helper="int_from_str",
    key=("small", "int"),
    notes="py2many emits `$0 as i32`, which does not compile for a str. Python strips "
    "surrounding whitespace, accepts a sign and `_` separators and raises "
    "ValueError otherwise; Rust str::parse::<i64> rejects whitespace and `_`.",
)
e(
    "int",
    "p2r::int_from_str_radix($0, $1)",
    types=["str"],
    arity="2",
    status=NRH,
    helper="int_from_str_radix",
    key=("small", "int"),
    notes="int(s, base): base 0 and prefix handling (0x, 0o, 0b) follow Python.",
)
e(
    "int",
    "p2r::float_to_int($0)",
    types=["float"],
    arity="1",
    status=NRH,
    helper="float_to_int",
    key=("small", "int"),
    notes="Truncates toward zero like Python, but Python raises ValueError for nan "
    "and OverflowError for inf; Rust `as` saturates and maps nan to 0 "
    "(verified: f64::NAN as i64 == 0, 1e30 as i64 == i64::MAX). py2many also uses "
    "i32, which saturates at 2^31.",
)
e(
    "int",
    "$0 as i64",
    types=["bool"],
    arity="1",
    key=("small", "int"),
    notes="py2many uses i32; this build maps Python int to i64.",
)
e("int", "$0", types=["int"], arity="1", key=("small", "int"), notes="Identity.")
e("int", "0i64", types=[], arity="0", key=("small", "int"), emits="0")

# float()
e(
    "float",
    "$0 as f64",
    types=["int"],
    arity="1",
    key=("small", "float"),
    notes="Both round to nearest; Python raises OverflowError only for huge bigints.",
)
e(
    "float",
    "p2r::float_from_str($0)",
    types=["str"],
    arity="1",
    status=NRH,
    helper="float_from_str",
    key=("small", "float"),
    notes="Python accepts whitespace padding, `_` separators, `inf`, `nan`, `infinity` "
    "(any case); Rust f64::from_str accepts a different subset.",
)
e("float", "$0", types=["float"], arity="1", key=("small", "float"), notes="Identity.")
e("float", "0.0f64", types=[], arity="0", key=("small", "float"), emits="0.0")

# bool()
e(
    "bool",
    "($0 != 0)",
    types=["int"],
    arity="1",
    key=("small", "bool"),
    notes="py2many applies `!= 0` to every type, which is invalid for str/list.",
)
e(
    "bool",
    "($0 != 0.0)",
    types=["float"],
    arity="1",
    status=FIXED,
    key=("small", "bool"),
    notes="nan is truthy in Python and `nan != 0.0` is true in Rust, so this agrees.",
)
e(
    "bool",
    "!$0.is_empty()",
    types=["str", "list", "dict", "set", "bytes"],
    arity="1",
    status=FIXED,
    key=("small", "bool"),
    notes="Truthiness of containers is non-emptiness. py2many's `!= 0` does not compile.",
)
e(
    "bool",
    "p2r::truthy(&$0)",
    types=["Optional", "user-class"],
    arity="1",
    status=NRH,
    helper="truthy",
    key=("small", "bool"),
    notes="Option<i64> is truthy only when Some and non-zero; classes follow __bool__ "
    "then __len__. A Truthy trait implemented per type.",
)
e("bool", "false", types=[], arity="0", key=("small", "bool"))

# abs / round
e(
    "abs",
    "$0.abs()",
    types=["int", "float"],
    arity="1",
    notes="py2many has no abs mapping (verified: `abs(-3)` is emitted verbatim as an "
    "undefined function). i64::MIN.abs() overflows (panic in debug, wrap in "
    "release); Python never overflows.",
)
e(
    "round",
    "p2r::round_half_even($0)",
    types=["float"],
    arity="1",
    status=NRH,
    helper="round_half_even",
    min_rust="1.77",
    notes="Python 3 rounds half to even (round(2.5) == 2) and returns int; f64::round "
    "rounds half away from zero (verified: 2.5.round() == 3). Inline "
    "$0.round_ties_even() as i64 is correct for finite values, but Python raises "
    "ValueError/OverflowError for nan/inf, hence the helper. py2many has no mapping.",
)
e(
    "round",
    "p2r::round_ndigits($0, $1)",
    types=["float"],
    arity="2",
    status=NRH,
    helper="round_ndigits",
    notes="round(x, n) is correctly rounded on the exact binary value (round(2.675, 2) "
    "== 2.67). Multiply-round-divide is wrong; use a decimal-exact algorithm.",
)
e(
    "round",
    "p2r::round_ndigits_int($0, $1)",
    types=["int"],
    arity="2",
    status=NRH,
    helper="round_ndigits_int",
    notes="Negative ndigits rounds an int half to even (round(25, -1) == 20).",
)

# min / max
e(
    "min",
    "std::cmp::min($0, $1)",
    types=["int", "str"],
    arity="2",
    key=("dispatch", "min"),
    notes="cmp::min returns the first argument on a tie, like Python.",
)
e(
    "min",
    "[$args].into_iter().min().unwrap()",
    types=["int", "str"],
    arity="3+",
    status=FIXED,
    key=("dispatch", "min"),
    notes="py2many emits cmp::min with every argument, but cmp::min takes exactly two.",
)
e(
    "max",
    "std::cmp::max($0, $1)",
    types=["int", "str"],
    arity="2",
    key=("dispatch", "max"),
    notes="cmp::max returns the SECOND argument on a tie; Python returns the first. "
    "Unobservable for plain ints/strs, observable for objects compared by key.",
)
e(
    "max",
    "[$args].into_iter().max().unwrap()",
    types=["int", "str"],
    arity="3+",
    status=FIXED,
    key=("dispatch", "max"),
    notes="Iterator::max returns the LAST maximal element; Python returns the first. "
    "Unobservable for totally ordered scalars.",
)
e(
    "min",
    "p2r::min_f64($0, $1)",
    types=["float"],
    arity="2",
    status=NRH,
    helper="min_f64",
    key=("dispatch", "min"),
    notes="py2many wraps floats in float_ord::FloatOrd (total order: nan greatest, "
    "-0.0 < 0.0) and adds a crate dependency. Python min(a, b) is `b if b < a "
    "else a`, so min(nan, 1.0) is nan and min(1.0, nan) is 1.0. f64::min "
    "ignores nan.",
)
e(
    "max",
    "p2r::max_f64($0, $1)",
    types=["float"],
    arity="2",
    status=NRH,
    helper="max_f64",
    key=("dispatch", "max"),
    notes="Python max(a, b) is `b if b > a else a`; see min notes for nan.",
)
e(
    "min",
    '$0.iter().cloned().min().expect("min() arg is an empty sequence")',
    types=["list[int]", "list[str]", "set"],
    arity="1",
    status=FIXED,
    key=("dispatch", "min"),
    emits="$0.iter().min()  (+ `?` appended by result_type)",
    notes="py2many leaves an Option and appends `?`, which does not compile in a "
    "function that returns a plain value (verified: `max(xs)?`). Python raises "
    "ValueError on empty input.",
)
e(
    "max",
    '$0.iter().cloned().max().expect("max() arg is an empty sequence")',
    types=["list[int]", "list[str]", "set"],
    arity="1",
    status=FIXED,
    key=("dispatch", "max"),
    emits="$0.iter().max()  (+ `?` appended by result_type)",
    notes="Last-maximal vs first-maximal is unobservable for scalars.",
)
e(
    "min",
    "p2r::iter_min_f64($0.iter().copied())",
    types=["list[float]"],
    arity="1",
    status=NRH,
    helper="iter_min_f64",
    key=("dispatch", "min"),
    notes="f64 is not Ord; nan handling must follow Python's `<` scan.",
)
e(
    "max",
    "p2r::iter_max_f64($0.iter().copied())",
    types=["list[float]"],
    arity="1",
    status=NRH,
    helper="iter_max_f64",
    key=("dispatch", "max"),
)
e(
    "min",
    '$0.iter().min_by_key($key).expect("min() arg is an empty sequence")',
    types=["list"],
    arity="1+key",
    key=("dispatch", "min"),
    notes="min_by_key returns the first minimal element, like Python.",
)
e(
    "max",
    "p2r::max_by_key_first($0.iter(), $key)",
    types=["list"],
    arity="1+key",
    status=NRH,
    helper="max_by_key_first",
    key=("dispatch", "max"),
    notes="Iterator::max_by_key returns the last maximal element; Python's max(key=) "
    "returns the first.",
)
e(
    "min",
    "$0.iter().cloned().min().unwrap_or($default)",
    types=["list[int]"],
    arity="1+default",
    key=("dispatch", "min"),
)

# sum
e(
    "sum",
    "$0.iter().sum::<i64>()",
    types=["list[int]"],
    arity="1",
    key=("small", "sum"),
    notes="py2many emits `.iter().sum()` with no type, which fails inference (E0283) "
    "unless a let annotation happens to exist. Overflow panics in debug and "
    "wraps in release; Python ints never overflow.",
)
e(
    "sum",
    "p2r::sum_f64($0.iter().copied())",
    types=["list[float]"],
    arity="1",
    status=NRH,
    helper="sum_f64",
    key=("small", "sum"),
    notes="CPython 3.12+ sums floats with Neumaier compensated summation, so a naive "
    "fold gives different last digits (sum([0.1] * 10) is 1.0 in CPython 3.12+, "
    "0.9999999999999999 with a plain fold). The helper must mirror that.",
)
e(
    "sum",
    "$0.iter().sum::<i64>() + $1",
    types=["list[int]"],
    arity="2",
    key=("small", "sum"),
    notes="sum(xs, start).",
)

# range
e(
    "range",
    "(0..$0)",
    arity="1",
    key=("dispatch", "range"),
    notes="Negative stop yields an empty range in both languages. Cast the loop "
    "variable to usize before indexing.",
)
e("range", "($0..$1)", arity="2", key=("dispatch", "range"))
e(
    "range",
    "($0..$1).step_by($2 as usize)",
    arity="3 (positive literal step)",
    key=("dispatch", "range"),
    emits="($0..$1).step_by($2)",
    notes="py2many does the same but emits the step unchanged.",
)
e(
    "range",
    "(($1 + 1)..=$0).rev().step_by(((-($2)) as i64) as usize)",
    arity="3 (negative literal step)",
    status=FIXED,
    key=("dispatch", "range"),
    emits="($0..$1).step_by($2)",
    notes="Verified: py2many emits `(10..0).step_by(-1)` for range(10, 0, -1), which "
    "does not compile and would be empty anyway. $1 + 1 overflows only when "
    "$1 == i64::MAX.",
)
e(
    "range",
    "p2r::range3($0, $1, $2)",
    arity="3 (dynamic step)",
    status=NRH,
    helper="range3",
    key=("dispatch", "range"),
    notes="Step sign is unknown at compile time. Step 0 raises ValueError.",
)
e(
    "xrange",
    "(0..$0)",
    arity="1",
    status="unsupported",
    key=("dispatch", "xrange"),
    notes="Python 2 only; reject instead of aliasing to range.",
)

# print
e("print", "println!()", arity="0", key=("dispatch", "print"))
e(
    "print",
    'println!("{}", $0)',
    types=["str", "int"],
    arity="1",
    key=("dispatch", "print"),
    emits='println!("{}", $0);',
    notes="Same output as Python for str and i64.",
)
e(
    "print",
    'println!("{}", if $0 { "True" } else { "False" })',
    types=["bool"],
    arity="1",
    key=("dispatch", "print"),
    notes="py2many does this via PrintBoolRewriter but only for a single argument.",
)
e(
    "print",
    'println!("{}", p2r::float_repr($0))',
    types=["float"],
    arity="1",
    status=NRH,
    helper="float_repr",
    key=("dispatch", "print"),
    notes='Verified: py2many prints `println!("{}", x)`, giving `1` for 1.0.',
)
e(
    "print",
    'println!("{}", p2r::py_repr(&$0))',
    types=["list", "dict", "set", "tuple", "None"],
    arity="1",
    status=NRH,
    helper="py_repr",
    key=("dispatch", "print"),
    notes="py2many special-cases only list printing (quotes str elements); dicts, "
    "tuples, None and nested lists are not handled.",
)
e(
    "print",
    "p2r::print_args!($args)",
    arity="2+",
    status=NRH,
    helper="print_args",
    key=("dispatch", "print"),
    notes="Arguments are joined by a single space and each is formatted like "
    "str(). py2many builds `{} {}` but formats each with Display, so "
    "bool/float/None differ. A macro because the arguments have different types.",
)
e(
    "print",
    'print!("{}", $0)',
    types=["str"],
    arity='1+end=""',
    key=("dispatch", "print"),
    notes="Verified: py2many drops end= and sep= keywords and still emits println!. "
    "Flush is not forced; Python's stdout is also line-buffered on a tty.",
)
e(
    "print",
    'eprintln!("{}", $0)',
    types=["str"],
    arity="1+file=sys.stderr",
    key=("dispatch", "print"),
)
e(
    "print",
    "p2r::print_args_sep!($sep, $args)",
    arity="2+sep",
    status=NRH,
    helper="print_args",
    key=("dispatch", "print"),
)

# exit / input
e(
    "sys.exit",
    "std::process::exit($0)",
    types=["int"],
    arity="1",
    key=("func", "sys.exit"),
    notes="Python raises SystemExit, so `finally` blocks and atexit handlers run; "
    "process::exit skips destructors and unflushed BufWriters.",
)
e("sys.exit", "std::process::exit(0)", arity="0", key=("func", "sys.exit"))
e(
    "sys.exit",
    '{ eprintln!("{}", $0); std::process::exit(1) }',
    types=["str"],
    arity="1",
    status=FIXED,
    key=("func", "sys.exit"),
    notes='sys.exit("msg") prints msg to stderr and exits with status 1. py2many '
    "passes the string to process::exit, which does not compile.",
)
e(
    "input",
    "p2r::input($0)",
    arity="0-1",
    status=NRH,
    helper="input",
    notes="Writes the prompt, flushes stdout, strips the trailing newline, raises "
    "EOFError at end of input.",
)

# introspection
e(
    "isinstance",
    "true",
    types=["statically known"],
    arity="2",
    status="compile-time",
    notes="py2many has no Rust mapping. Resolve from IR types at transpile time and "
    "emit a constant; there is no runtime type test for monomorphic code.",
)
e(
    "isinstance",
    "matches!($0, $Enum::$Variant(_))",
    types=["Union"],
    arity="2",
    status="compile-time",
    notes="A Union[int, str] value becomes a generated enum; isinstance becomes a match.",
)
for _name, _why in [
    ("type", "type(x) == int is compile-time; a runtime type object has no Rust form"),
    ("getattr", "dynamic attribute access; py2many emits `obj: object` and the call verbatim"),
    ("setattr", "dynamic attribute mutation"),
    ("hasattr", "dynamic attribute test"),
    ("eval", "no embedded interpreter"),
    ("exec", "no embedded interpreter"),
    ("id", "object identity has no stable Rust equivalent"),
    (
        "hash",
        "str hashing is randomised per process in CPython (PYTHONHASHSEED); "
        "values cannot be reproduced",
    ),
    ("callable", "decide statically from the type"),
]:
    e(_name, "", arity="1", status="unsupported", notes=_why + ". Reject loudly.")

# chr / ord / base conversions
e(
    "chr",
    "p2r::chr($0)",
    types=["int"],
    arity="1",
    status=NRH,
    helper="chr",
    notes="py2many has no mapping. char::from_u32 rejects surrogates (0xD800..0xDFFF), "
    "which Python str allows; Python raises ValueError above 0x10FFFF.",
)
e(
    "ord",
    "p2r::ord(&$0)",
    types=["str"],
    arity="1",
    status=NRH,
    helper="ord",
    notes="Requires a string of exactly one code point, else TypeError.",
)
e(
    "hex",
    "p2r::hex($0)",
    types=["int"],
    arity="1",
    status=NRH,
    helper="hex",
    notes="hex(-255) is '-0xff'; Rust {:x} on a negative i64 prints two's complement "
    "(verified: ffffffffffffff01).",
)
e(
    "bin",
    "p2r::bin($0)",
    types=["int"],
    arity="1",
    status=NRH,
    helper="bin",
    notes="Same sign handling as hex; prefix 0b.",
)
e(
    "oct",
    "p2r::oct($0)",
    types=["int"],
    arity="1",
    status=NRH,
    helper="oct",
    notes="Same sign handling as hex; prefix 0o.",
)
e(
    "divmod",
    "p2r::divmod($0, $1)",
    types=["int", "float"],
    arity="2",
    status=NRH,
    helper="divmod",
    notes="Floor semantics: the remainder takes the divisor's sign.",
)
e(
    "pow",
    "p2r::int_pow($0, $1)",
    types=["int"],
    arity="2",
    status=NRH,
    helper="int_pow",
    notes="Negative exponent returns a float in Python; restrict to a non-negative "
    "literal exponent or reject. Overflow must be checked.",
)
e(
    "pow",
    "p2r::pow_mod($0, $1, $2)",
    types=["int"],
    arity="3",
    status=NRH,
    helper="pow_mod",
    notes="Modular exponentiation without intermediate overflow.",
)
e(
    "pow",
    "$0.powf($1)",
    types=["float"],
    arity="2",
    notes="Python float ** float raises on 0.0 ** -1 and returns complex for a "
    "negative base with fractional exponent.",
)

# any / all / sorted / reversed / enumerate / zip / map / filter
e(
    "any",
    "$0.iter().any(|b| *b)",
    types=["list[bool]"],
    arity="1",
    notes="A generator argument any(p(x) for x in xs) becomes xs.iter().any(|x| p(x)).",
)
e(
    "all",
    "$0.iter().all(|b| *b)",
    types=["list[bool]"],
    arity="1",
    notes="all([]) is True, as for Iterator::all.",
)
e(
    "sorted",
    "{ let mut v = $0.to_vec(); v.sort(); v }",
    types=["list[int]", "list[str]"],
    arity="1",
    notes="Both sorts are stable. UTF-8 byte order equals code-point order, "
    "so str ordering matches Python.",
)
e(
    "sorted",
    "p2r::sorted_f64($0)",
    types=["list[float]"],
    arity="1",
    status=NRH,
    helper="sorted_f64",
    notes="f64 is not Ord. total_cmp orders -0.0 before 0.0 while Python treats them "
    "equal and keeps input order; use partial_cmp semantics.",
)
e(
    "sorted",
    "{ let mut v = $0.to_vec(); v.sort_by_cached_key($key); v }",
    types=["list"],
    arity="1+key",
    notes="sort_by_cached_key calls the key once per element, like Python.",
)
e(
    "sorted",
    "{ let mut v = $0.to_vec(); v.sort_by(|a, b| b.cmp(a)); v }",
    types=["list[int]", "list[str]"],
    arity="1+reverse=True",
    notes="Python's reverse=True keeps equal elements in original order. Do NOT "
    "sort() then reverse(): that reverses ties.",
)
e(
    "reversed",
    "$0.iter().rev()",
    types=["list"],
    arity="1",
    key=("small", "reversed"),
    notes="Yields references; add .cloned() where values are needed.",
)
e(
    "reversed",
    "$0.chars().rev()",
    types=["str"],
    arity="1",
    key=("small", "reversed"),
    notes="py2many's .iter().rev() does not exist on str.",
)
e(
    "enumerate",
    "$0.iter().enumerate().map(|(i, x)| (i as i64, x))",
    types=["list"],
    arity="1",
    status=FIXED,
    key=("small", "enumerate"),
    notes="py2many yields (usize, &T); Python yields (int, T).",
)
e(
    "enumerate",
    "$0.iter().enumerate().map(|(i, x)| (i as i64 + $1, x))",
    types=["list"],
    arity="2",
    status=FIXED,
    key=("small", "enumerate"),
    notes="Verified: py2many drops the start argument.",
)
e(
    "zip",
    "$0.iter().zip($1.iter())",
    types=["list"],
    arity="2",
    notes="py2many has no zip mapping (verified: emitted as `zip(xs, xs)`). Both stop "
    "at the shortest input. zip(strict=True) is unsupported.",
)
e(
    "zip",
    "$0.iter().zip($1.iter()).zip($2.iter()).map(|((a, b), c)| (a, b, c))",
    types=["list"],
    arity="3",
)
e(
    "map",
    "$1.iter().map($0)",
    arity="2",
    key=("small", "map"),
    notes="Lazy in both languages. The closure receives &T. Multi-iterable map is unsupported.",
)
e(
    "filter",
    "$1.iter().filter($0)",
    arity="2",
    status=FIXED,
    key=("small", "filter"),
    emits="$1.into_iter().filter($0)",
    notes="py2many consumes the list with into_iter(); that moves it and breaks later "
    "uses. The closure receives &&T. filter(None, xs) is unsupported.",
)

# constructors
e(
    "list",
    "$0.collect::<Vec<_>>()",
    types=["iterator"],
    arity="1",
    key=("small", "list"),
    notes="Valid only when $0 is already an iterator; py2many applies it to every type.",
)
e("list", "$0.clone()", types=["list"], arity="1", status=FIXED, key=("small", "list"))
e(
    "list",
    "$0.chars().map(|c| c.to_string()).collect::<Vec<String>>()",
    types=["str"],
    arity="1",
    status=FIXED,
    key=("small", "list"),
)
e(
    "list",
    "$0.keys().cloned().collect::<Vec<_>>()",
    types=["dict"],
    arity="1",
    status=FIXED,
    crates=INDEXMAP,
    key=("small", "list"),
    notes="Order is insertion order only with IndexMap; HashMap order is arbitrary.",
)
e(
    "list",
    "$0.iter().cloned().collect::<Vec<_>>()",
    types=["set"],
    arity="1",
    status=FIXED,
    key=("small", "list"),
    notes="Set iteration order is unspecified in both languages; never rely on it.",
)
e("list", "Vec::new()", arity="0", key=("small", "list"))
e(
    "set",
    "$0.iter().cloned().collect::<HashSet<_>>()",
    types=["list"],
    arity="1",
    imports=("std::collections::HashSet",),
    notes="py2many has no set() mapping. Iteration order differs from CPython.",
)
e("set", "HashSet::new()", arity="0", imports=("std::collections::HashSet",))
e(
    "dict",
    "IndexMap::new()",
    arity="0",
    crates=INDEXMAP,
    imports=("indexmap::IndexMap",),
    notes="Python dicts keep insertion order; std HashMap does not, and py2many maps "
    "dict to HashMap.",
)
e(
    "dict",
    "$0.into_iter().collect::<IndexMap<_, _>>()",
    types=["list[tuple]"],
    arity="1",
    crates=INDEXMAP,
    imports=("indexmap::IndexMap",),
)
e(
    "tuple",
    "",
    types=["any"],
    arity="1",
    status="unsupported",
    notes="Tuple arity is part of the Rust type; only literal tuples are supported.",
)

# open / files / os / time / random / asyncio
e(
    "open",
    "",
    arity="1-2",
    status="unsupported",
    key=("func", "open"),
    notes="py2many emits File::open with `pylib::FileReadString`-style traits from an "
    "external crate that python2rust does not depend on. Text mode also "
    "translates newlines and decodes with a locale default; map the `with "
    "open(...) as f: f.read()` idiom to a helper later.",
)
e(
    "f.read",
    "",
    arity="0-1",
    status="unsupported",
    key=("func", "f.read"),
    notes="py2many dispatches on the literal variable name `f`; any variable named f "
    "triggers it. Do not copy name-based dispatch.",
)
e(
    "f.write",
    "",
    arity="1",
    status="unsupported",
    key=("func", "f.write"),
    notes="Name-based dispatch on `f`; see f.read.",
)
e(
    "f.close",
    "",
    arity="0",
    status="unsupported",
    key=("func", "f.close"),
    notes="py2many emits drop(f); with-statements need scope-based closing.",
)
e("tempfile.NamedTemporaryFile", "", status="unsupported", key=("func", "NamedTemporaryFile"))
e(
    "io.TextIOWrapper.read",
    "",
    status="unsupported",
    key=("func", "io.TextIOWrapper.read"),
    notes="py2many's table defines this key twice (a read handler and a write "
    "handler); the second silently replaces the first. Both handlers return None.",
)
e(
    "parse_args",
    "",
    status="unsupported",
    key=("func", "parse_args"),
    notes="py2many dispatches any `.parse_args` call to structopt.",
)
e(
    "Error",
    "",
    status="unsupported",
    key=("func", "Error"),
    notes="py2many emits anyhow::bail!(...) for any call named Error.",
)
e(
    "os.unlink",
    'std::fs::remove_file($0).expect("os.unlink failed")',
    arity="1",
    status=FIXED,
    key=("func", "os.unlink"),
    emits="std::fs::remove_file($0)?",
    notes="py2many appends `?`, which requires the caller to return Result.",
)
e(
    "time.time",
    "std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)"
    '.expect("clock before epoch").as_secs_f64()',
    arity="0",
    status=FIXED,
    key=("func", "time.time"),
    emits="pylib::time()",
    notes="py2many calls a `pylib` crate that does not exist outside py2many.",
)
e(
    "time.sleep",
    "std::thread::sleep(std::time::Duration::from_secs_f64($0))",
    arity="1",
    notes="Negative values raise ValueError in Python and panic in Duration.",
)
e(
    "time.perf_counter",
    "p2r::perf_counter()",
    arity="0",
    status=NRH,
    helper="perf_counter",
    notes="Needs a process-wide Instant anchor.",
)
e(
    "random.seed",
    "p2r::random_seed($0)",
    arity="1",
    status=NRH,
    helper="random_seed",
    key=("func", "random.seed"),
    notes="py2many calls pylib::random::reseed_from_f64. A seed only reproduces "
    "CPython output if MT19937 and seeding match; the rand crate does not.",
)
e(
    "random.random",
    "p2r::random_random()",
    arity="0",
    status=NRH,
    helper="random_random",
    key=("func", "random.random"),
)
e(
    "random.randint",
    "p2r::random_randint($0, $1)",
    arity="2",
    status=NRH,
    helper="random_randint",
    notes="Inclusive of both ends.",
)
e("random.choice", "p2r::random_choice(&$0)", arity="1", status=NRH, helper="random_choice")
e(
    "asyncio.run",
    "",
    arity="1",
    status="unsupported",
    key=("small", "asyncio.run"),
    emits="block_on($0)  [use futures::executor::block_on]",
    notes="Needs an executor decision (tokio vs futures). Verified: py2many treats "
    "locals of an async def as module-level (`pub const x = ...`) because its "
    "scope tracking ignores AsyncFunctionDef.",
)
e(
    "sys.argv",
    "std::env::args().collect::<Vec<String>>()",
    kind="attribute",
    status=FIXED,
    source="pyrs/transpiler.py:visit_Attribute",
    emits="env::args().map(|s| &*Box::leak(s.into_boxed_str())).collect()",
    notes="py2many leaks every argument with Box::leak to obtain &'static str.",
)
e(
    "os.getenv",
    "std::env::var($0).ok()",
    arity="1",
    types=["str"],
    notes="Returns Option<String>; os.getenv(k, d) is .unwrap_or_else(|| d).",
)

# fixed-width casts (py2many dialect: ctypes names, not builtins)
for _w in ("i8", "i16", "i32", "i64", "u8", "u16", "u32", "u64"):
    e(
        _w,
        f"$0 as {_w}",
        arity="1",
        key=("small", _w),
        notes="py2many dialect (also spelled ctypes.c_"
        + ("u" if _w[0] == "u" else "")
        + "int"
        + _w[1:]
        + "). `as` wraps integers like ctypes but saturates floats.",
    )

# --- math -------------------------------------------------------------------

_ERR = (
    "ERROR-GAP: Python raises ValueError (math domain error) or OverflowError; "
    "Rust returns nan/inf."
)
for _name, _rust, _note in [
    ("sin", "$0.sin()", _ERR),
    ("cos", "$0.cos()", _ERR),
    ("tan", "$0.tan()", _ERR),
    ("asin", "$0.asin()", _ERR),
    ("acos", "$0.acos()", _ERR),
    ("atan", "$0.atan()", ""),
]:
    e(
        f"math.{_name}",
        _rust,
        types=["float"],
        arity="1",
        key=("func", f"math.{_name}"),
        notes=_note,
    )
e("math.pow", "$0.powf($1)", types=["float"], arity="2", key=("func", "math.pow"), notes=_ERR)
e(
    "math.floor",
    "$0.floor() as i64",
    types=["float"],
    arity="1",
    status=FIXED,
    key=("small", "floor"),
    notes="py2many casts to i32 with a comment calling it a hack. Python raises on "
    "nan/inf; `as` saturates.",
)
e("math.ceil", "$0.ceil() as i64", types=["float"], arity="1", notes=_ERR)
e("math.trunc", "$0.trunc() as i64", types=["float"], arity="1")
for _name, _rust, _note in [
    ("sqrt", "$0.sqrt()", _ERR),
    ("exp", "$0.exp()", _ERR),
    ("expm1", "$0.exp_m1()", ""),
    ("log10", "$0.log10()", _ERR),
    ("log2", "$0.log2()", _ERR),
    ("log1p", "$0.ln_1p()", _ERR),
    ("cbrt", "$0.cbrt()", ""),
    ("exp2", "$0.exp2()", ""),
    ("fabs", "$0.abs()", ""),
    ("sinh", "$0.sinh()", ""),
    ("cosh", "$0.cosh()", ""),
    ("tanh", "$0.tanh()", ""),
    ("asinh", "$0.asinh()", ""),
    ("acosh", "$0.acosh()", _ERR),
    ("atanh", "$0.atanh()", _ERR),
    ("degrees", "$0.to_degrees()", ""),
    ("radians", "$0.to_radians()", ""),
    ("isnan", "$0.is_nan()", ""),
    ("isinf", "$0.is_infinite()", ""),
    ("isfinite", "$0.is_finite()", ""),
]:
    e(f"math.{_name}", _rust, types=["float"], arity="1", notes=_note)
e("math.log", "$0.ln()", types=["float"], arity="1", notes=_ERR)
e(
    "math.log",
    "$0.ln() / $1.ln()",
    types=["float"],
    arity="2",
    notes="Python also computes log(x) / log(base).",
)
e("math.atan2", "$0.atan2($1)", types=["float"], arity="2")
e("math.hypot", "$0.hypot($1)", types=["float"], arity="2")
e("math.copysign", "$0.copysign($1)", types=["float"], arity="2")
e(
    "math.fmod",
    "($0 % $1)",
    types=["float"],
    arity="2",
    notes="Rust f64 % is C fmod (sign of dividend), identical to math.fmod. It is NOT "
    "Python's % operator (sign of divisor). ERROR-GAP: fmod(x, 0.0) raises.",
)
e(
    "math.gcd",
    "p2r::gcd($0, $1)",
    types=["int"],
    arity="2",
    status=NRH,
    helper="gcd",
    notes="Result is non-negative; gcd(0, 0) == 0.",
)
e("math.lcm", "p2r::lcm($0, $1)", types=["int"], arity="2", status=NRH, helper="lcm")
e(
    "math.factorial",
    "p2r::factorial($0)",
    types=["int"],
    arity="1",
    status=NRH,
    helper="factorial",
    notes="Overflows i64 at 21!; Python returns a bigint.",
)
e("math.comb", "p2r::comb($0, $1)", types=["int"], arity="2", status=NRH, helper="comb")
e("math.perm", "p2r::perm($0, $1)", types=["int"], arity="2", status=NRH, helper="perm")
e(
    "math.isqrt",
    "p2r::isqrt($0)",
    types=["int"],
    arity="1",
    status=NRH,
    helper="isqrt",
    notes="Exact integer square root; (x as f64).sqrt() is wrong above 2^52.",
)
e(
    "math.prod",
    "$0.iter().product::<i64>()",
    types=["list[int]"],
    arity="1",
    notes="Overflow as for sum.",
)
e(
    "math.fsum",
    "p2r::fsum($0.iter().copied())",
    types=["list[float]"],
    arity="1",
    status=NRH,
    helper="fsum",
    notes="Exact partial sums (Shewchuk), unlike sum().",
)
e(
    "math.isclose",
    "p2r::isclose($0, $1)",
    types=["float"],
    arity="2",
    status=NRH,
    helper="isclose",
    notes="Defaults rel_tol=1e-09, abs_tol=0.0; symmetric test.",
)
e("math.pi", "std::f64::consts::PI", kind="constant")
e("math.e", "std::f64::consts::E", kind="constant")
e("math.tau", "std::f64::consts::TAU", kind="constant")
e("math.inf", "f64::INFINITY", kind="constant")
e("math.nan", "f64::NAN", kind="constant")

# --- operators --------------------------------------------------------------

_OV = (
    "Python ints are unbounded. A faithful build needs checked arithmetic "
    "(panic with a clear message), i128, or a bigint; wrapping silently "
    "changes results."
)
for _sym, _fn, _method in (
    ("+", "int_add", "add"),
    ("-", "int_sub", "sub"),
    ("*", "int_mul", "mul"),
):
    e(
        _sym,
        f"p2r::{_fn}($0, $1)",
        kind="operator",
        types=["int"],
        arity="2",
        status=NRH,
        helper=_fn,
        key=("symbol", {"+": "Add", "-": "Sub", "*": "Mult"}[_sym]),
        notes=_OV,
    )
    e(
        _sym,
        f"($0 {_sym} $1)",
        kind="operator",
        types=["int"],
        arity="2 (range-proven)",
        key=("symbol", {"+": "Add", "-": "Sub", "*": "Mult"}[_sym]),
        notes="Use only when range analysis proves no overflow (e.g. loop counters "
        "bounded by a len()).",
    )
    e(
        _sym,
        f"($0 {_sym} $1)",
        kind="operator",
        types=["float"],
        arity="2",
        key=("symbol", {"+": "Add", "-": "Sub", "*": "Mult"}[_sym]),
        notes="py2many also widens narrower operands with `as` casts using its "
        "width-rank table (i8 + i8 yields i16); that changes the declared type "
        "of the result relative to the source annotation.",
    )
e(
    "+",
    'format!("{}{}", $0, $1)',
    kind="operator",
    types=["str"],
    arity="2",
    notes="Avoids moving the left operand.",
)
e("+", "[$0.as_slice(), $1.as_slice()].concat()", kind="operator", types=["list"], arity="2")
e(
    "/",
    "p2r::truediv($0 as f64, $1 as f64)",
    kind="operator",
    types=["int", "float"],
    arity="2",
    status=NRH,
    helper="truediv",
    key=("symbol", "Div"),
    notes="Python true division always yields float and raises ZeroDivisionError for "
    "a zero divisor (even 1.0 / 0.0); Rust yields inf/nan. py2many does emit the "
    "`as f64` casts for int/int but has no zero check.",
)
e(
    "//",
    "p2r::floordiv($0, $1)",
    kind="operator",
    types=["int"],
    arity="2",
    status=NRH,
    helper="floordiv",
    key=("symbol", "FloorDiv"),
    emits="$0 / $1",
    notes="Verified: py2many maps // to `/`. Rust truncates toward zero, Python floors "
    "(-7 // 2 == -4, Rust -7 / 2 == -3). Also raises ZeroDivisionError. "
    "div_euclid is not a fix: (-7).div_euclid(-2) == 4, Python gives 3.",
)
e(
    "//",
    "p2r::floordiv_f64($0, $1)",
    kind="operator",
    types=["float"],
    arity="2",
    status=NRH,
    helper="floordiv_f64",
    key=("symbol", "FloorDiv"),
    emits="$0 / $1",
    notes="Not (a / b).floor(): 1 // 0.1 is 9.0 in Python but floor(1 / 0.1) is 10.0.",
)
e(
    "%",
    "p2r::mod_floor($0, $1)",
    kind="operator",
    types=["int"],
    arity="2",
    status=NRH,
    helper="mod_floor",
    key=("symbol", "Mod"),
    emits="$0 % $1",
    notes="Verified: py2many maps % to Rust %. The result takes the dividend's sign in "
    "Rust (-7 % 2 == -1) and the divisor's in Python (== 1). rem_euclid is "
    "wrong for a negative divisor (7 % -2 is -1 in Python).",
)
e(
    "%",
    "p2r::fmod_py($0, $1)",
    kind="operator",
    types=["float"],
    arity="2",
    status=NRH,
    helper="fmod_py",
    key=("symbol", "Mod"),
    emits="$0 % $1",
    notes="Result has the divisor's sign; ZeroDivisionError on 0.0.",
)
e(
    "%",
    "",
    kind="operator",
    types=["str"],
    arity="2",
    status="unsupported",
    notes="printf-style formatting: translate a literal template to format! at "
    "compile time or reject.",
)
e(
    "**",
    "p2r::int_pow($0, $1)",
    kind="operator",
    types=["int"],
    arity="2",
    status=NRH,
    helper="int_pow",
    emits="pow($0, $1)",
    notes="Verified: py2many emits a call to an undefined `pow` function. Negative "
    "exponents give floats; overflow must be checked.",
)
e(
    "**",
    "$0.powi($1 as i32)",
    kind="operator",
    types=["float"],
    arity="2 (int literal exponent)",
    notes="powi can differ from pow in the last ulp.",
)
e(
    "**",
    "p2r::float_pow($0, $1)",
    kind="operator",
    types=["float"],
    arity="2",
    status=NRH,
    helper="float_pow",
    emits="pow($0, $1)",
    notes="Negative base with fractional exponent returns complex in Python; "
    "0.0 ** -1 raises ZeroDivisionError.",
)
e("@", "", kind="operator", arity="2", status="unsupported", notes="Matrix multiply.")
e(
    "<<",
    "p2r::shl($0, $1)",
    kind="operator",
    types=["int"],
    arity="2",
    status=NRH,
    helper="shl",
    key=("symbol", "LShift"),
    notes="Python shifts never overflow and a negative count raises ValueError; Rust "
    "panics (debug) or masks the count (release) when it is >= 64.",
)
e(
    ">>",
    "p2r::shr($0, $1)",
    kind="operator",
    types=["int"],
    arity="2",
    status=NRH,
    helper="shr",
    key=("symbol", "RShift"),
    notes="Shifting by >= 64 gives 0 or -1 in Python.",
)
for _sym, _op in (("&", "BitAnd"), ("|", "BitOr"), ("^", "BitXor")):
    e(
        _sym,
        f"($0 {_sym} $1)",
        kind="operator",
        types=["int", "bool"],
        arity="2",
        key=("symbol", _op),
        notes="Two's-complement semantics agree with Python within i64 range.",
    )
e(
    "-",
    "-$0",
    kind="operator",
    types=["int", "float"],
    arity="1",
    key=("symbol", "USub"),
    notes="-i64::MIN overflows.",
)
e(
    "+",
    "$0",
    kind="operator",
    types=["int", "float"],
    arity="1",
    notes="Unary plus: py2many has no UAdd entry and fails on it.",
)
e(
    "~",
    "!$0",
    kind="operator",
    types=["int"],
    arity="1",
    status=FIXED,
    notes="Verified: py2many has no Invert entry and emits `None(x)` for ~x. On signed "
    "Rust ints `!x` is bitwise not and equals -x - 1 like Python.",
)
e("not", "!$0", kind="operator", types=["bool"], arity="1", key=("symbol", "Not"))
e(
    "not",
    "!p2r::truthy(&$0)",
    kind="operator",
    types=["non-bool"],
    arity="1",
    status=NRH,
    helper="truthy",
    notes="not [] is True; not 0 is True.",
)
for _sym, _op in (
    ("==", "Eq"),
    ("!=", "NotEq"),
    ("<", "Lt"),
    (">", "Gt"),
    ("<=", "LtE"),
    (">=", "GtE"),
):
    e(
        _sym,
        f"($0 {_sym} $1)",
        kind="operator",
        types=["int", "float", "str", "list", "tuple"],
        arity="2",
        key=("symbol", _op),
        notes="str and Vec/tuple orderings are lexicographic by code point, matching "
        "Python. Mixed int/float compares exactly in Python; casting the int to "
        "f64 (what py2many does) loses precision above 2^53."
        if _sym == "=="
        else "Same ordering notes as ==.",
    )
e(
    "chained comparison",
    "{ let __a = $0; let __b = $1; __a < __b && __b < $2 }",
    kind="operator",
    arity="3+",
    status=FIXED,
    key=("symbol", "Lt"),
    emits="$0 < $1",
    notes="Shown for `<`; the same shape applies to every operator pair. "
    "Verified: py2many keeps only the first comparison (`1 < a < 10` becomes "
    "`1 < a`) with no error. The middle operand is evaluated once; the later "
    "comparison short-circuits.",
)
e(
    "is None",
    "$0.is_none()",
    kind="operator",
    types=["Optional"],
    arity="1",
    emits="Some($0) == None",
    notes="py2many rewrites to `Some(x) == None`, which does not compile for a non-Option x.",
)
e("is not None", "$0.is_some()", kind="operator", types=["Optional"], arity="1")
e(
    "is",
    "",
    kind="operator",
    arity="2",
    status="unsupported",
    key=("symbol", "Is"),
    emits="$0 == $1",
    notes="Verified: py2many maps `is` to `==`, so `a is b` on two equal lists is true. "
    "Identity needs Rc::ptr_eq or rejection.",
)
e(
    "is not",
    "",
    kind="operator",
    arity="2",
    status="unsupported",
    key=("symbol", "IsNot"),
    emits="$0 != $1",
    notes="py2many maps `is not` to `!=`; same identity-vs-equality problem as `is`.",
)
e("is True", "($0 == true)", kind="operator", types=["bool"], arity="1")
e(
    "in",
    "$1.contains($0)",
    kind="operator",
    types=["str"],
    arity="2",
    key=("symbol", "In"),
    notes="Substring test; $0 may be &str or char.",
)
e(
    "in",
    "$1.contains(&$0)",
    kind="operator",
    types=["list", "set", "range"],
    arity="2",
    key=("symbol", "In"),
)
e(
    "in",
    "$1.contains_key(&$0)",
    kind="operator",
    types=["dict"],
    arity="2",
    key=("symbol", "In"),
    notes="py2many handles this through annotation sniffing and string surgery on the "
    "generated text (`.keys()` suffix removal).",
)
e("not in", "!$1.contains(&$0)", kind="operator", types=["list", "set", "range"], arity="2")
e("and", "($0 && $1)", kind="operator", types=["bool"], arity="2", key=("symbol", "And"))
e("or", "($0 || $1)", kind="operator", types=["bool"], arity="2", key=("symbol", "Or"))
e(
    "or",
    "{ let __t = $0; if p2r::truthy(&__t) { __t } else { $1 } }",
    kind="operator",
    types=["non-bool"],
    arity="2",
    status=NRH,
    helper="truthy",
    notes="`x or default` returns an operand, not a bool. py2many always emits `||`.",
)
e(
    "and",
    "{ let __t = $0; if p2r::truthy(&__t) { $1 } else { __t } }",
    kind="operator",
    types=["non-bool"],
    arity="2",
    status=NRH,
    helper="truthy",
)
e(
    "x if c else y",
    "if $1 { $0 } else { $2 }",
    kind="syntax",
    arity="3",
    notes="$0 is the value when true, $1 the condition, $2 the value when false. "
    "Same lazy evaluation as Python.",
)

# --- subscripts and slices --------------------------------------------------

e(
    "list[i]",
    "$0[$1 as usize]",
    kind="subscript",
    types=["list"],
    arity="2 (index proven >= 0)",
    emits="$0[$1 as usize]",
    notes="Only when the index is a loop variable over range() or otherwise proven "
    "non-negative and in range.",
)
e(
    "list[i]",
    "$0[p2r::index($0.len(), $1)]",
    kind="subscript",
    types=["list"],
    arity="2",
    status=NRH,
    helper="index",
    notes="Verified: py2many emits `xs[-1]` unchanged for xs[-1] (compile error) and "
    "`as usize` casts wrap negative values to a huge number. Python accepts "
    "-len..len-1 and raises IndexError otherwise.",
)
e(
    "str[i]",
    "p2r::str_char_at(&$0, $1)",
    kind="subscript",
    types=["str"],
    arity="2",
    status=NRH,
    helper="str_char_at",
    notes="Indexing is by code point and returns a 1-char str. Rust indexes bytes and "
    "s[i..i+1] panics on a non-boundary.",
)
e("tuple[i]", "$0.$1", kind="subscript", types=["tuple"], arity="2 (literal index)")
e(
    "dict[k]",
    "$0[&$1]",
    kind="subscript",
    types=["dict"],
    arity="2",
    crates=INDEXMAP,
    notes="Panics on a missing key where Python raises KeyError. IndexMap and HashMap "
    "both implement Index<&Q>.",
)
e(
    "list[a:b]",
    "p2r::slice(&$0, Some($1), Some($2))",
    kind="slice",
    types=["list"],
    arity="3",
    status=NRH,
    helper="slice",
    notes="Python clamps out-of-range bounds and accepts negatives; Rust `&v[a..b]` "
    "panics. Verified: py2many emits `&xs[1..3]` and drops steps.",
)
e(
    "list[a:b:c]",
    "p2r::slice_step(&$0, $1, $2, $3)",
    kind="slice",
    types=["list"],
    arity="4",
    status=NRH,
    helper="slice_step",
)
e(
    "str[a:b]",
    "p2r::str_slice(&$0, Some($1), Some($2))",
    kind="slice",
    types=["str"],
    arity="3",
    status=NRH,
    helper="str_slice",
    notes="Bounds are code-point positions. Byte slicing panics on a non-boundary and "
    "returns different text on multi-byte input.",
)
e(
    "list[::-1]",
    "$0.iter().rev().cloned().collect::<Vec<_>>()",
    kind="slice",
    types=["list"],
    arity="1",
)
e(
    "str[::-1]",
    "$0.chars().rev().collect::<String>()",
    kind="slice",
    types=["str"],
    arity="1",
    notes="Reverses code points, as Python does (not grapheme clusters).",
)
e(
    "list[i] = v",
    "$0[$1 as usize] = $2;",
    kind="subscript-assign",
    types=["list"],
    arity="3 (index proven >= 0)",
)
e(
    "list[i] = v",
    "p2r::list_set(&mut $0, $1, $2);",
    kind="subscript-assign",
    types=["list"],
    arity="3",
    status=NRH,
    helper="list_set",
    notes="Negative index and IndexError.",
)
e(
    "dict[k] = v",
    "$0.insert($1, $2);",
    kind="subscript-assign",
    types=["dict"],
    arity="3",
    status=FIXED,
    crates=INDEXMAP,
    emits="$0[$1] = $2;",
    notes="Verified: py2many emits `d[k] = v`, which does not compile for HashMap "
    "(E0594, no IndexMut). insert keeps the original position of an existing key "
    "in IndexMap, like Python.",
)
e(
    "del dict[k]",
    "$0.shift_remove(&$1);",
    kind="statement",
    types=["dict"],
    arity="2",
    status=FIXED,
    crates=INDEXMAP,
    emits="drop($0[$1]);",
    notes="Verified: py2many maps `del` to drop(target), which does not remove "
    "anything. shift_remove keeps insertion order; swap_remove does not.",
)
e(
    "del list[i]",
    "p2r::list_del(&mut $0, $1);",
    kind="statement",
    types=["list"],
    arity="2",
    status=NRH,
    helper="list_del",
    emits="drop($0[$1]);",
)
e("+= (str)", "$0.push_str(&$1);", kind="statement", types=["str"], arity="2")
e("+= (list)", "$0.extend_from_slice(&$1);", kind="statement", types=["list"], arity="2")
e(
    "* (str)",
    "p2r::str_repeat(&$0, $1)",
    kind="operator",
    types=["str"],
    arity="2",
    status=NRH,
    helper="str_repeat",
    notes="'a' * -1 is '' in Python; `n as usize` on a negative count wraps and tries "
    "to allocate exabytes.",
)
e(
    "* (list)",
    "vec![$0; ($1).max(0) as usize]",
    kind="operator",
    types=["list (1 elt)"],
    arity="2",
    status=FIXED,
    key=("symbol", "Mult"),
    emits="vec![$0; $1]  (only when $1 is an int literal)",
    notes="py2many handles only an int literal count; a variable count is emitted as "
    "`[0]*n`, invalid Rust. Element must be Clone.",
)
e(
    "* (list)",
    "p2r::list_repeat(&$0, $1)",
    kind="operator",
    types=["list"],
    arity="2",
    status=NRH,
    helper="list_repeat",
)
e(
    "a, b = b, a",
    "($0, $1) = ($1, $0);",
    kind="syntax",
    arity="2",
    emits="let ($0, $1) = ($1, $0);",
    notes="Verified: py2many emits `let (a, b) = (b, a + b);` for every tuple "
    "assignment, even to existing variables. Inside a loop that shadows the "
    "outer a and b, so `fib(n)` returns 0 for every n and compiles cleanly. "
    "Rust 1.59+ supports destructuring assignment to existing places.",
)

# --- string methods ----------------------------------------------------------

_WS = (
    "Rust trims Unicode White_Space; Python trims chars with str.isspace(), which "
    "also includes U+001C..U+001F (verified: Rust keeps \\x1f)."
)
e(
    "str.lower",
    "$self.to_lowercase()",
    kind="method",
    types=["str"],
    arity="0",
    key=("str_method", "lower"),
    notes="Both use full Unicode lowercasing including the final-sigma rule. "
    "casefold() is different.",
)
e(
    "str.upper",
    "$self.to_uppercase()",
    kind="method",
    types=["str"],
    arity="0",
    key=("str_method", "upper"),
    notes="'ß'.upper() is 'SS' in both.",
)
e(
    "str.strip",
    "$self.trim()",
    kind="method",
    types=["str"],
    arity="0",
    key=("str_method", "strip"),
    notes=_WS,
)
e(
    "str.strip",
    "$self.trim_matches(|c| $0.contains(c))",
    kind="method",
    types=["str"],
    arity="1",
    status=FIXED,
    key=("str_method", "strip"),
    emits="$self.trim()",
    notes='Verified: py2many silently drops the chars argument (`s.strip("x")` '
    "becomes `s.trim()`). Python's argument is a character SET, not a "
    "prefix. Bind $0 to a variable first.",
)
e(
    "str.lstrip",
    "$self.trim_start()",
    kind="method",
    types=["str"],
    arity="0",
    key=("str_method", "lstrip"),
    notes=_WS,
)
e(
    "str.lstrip",
    "$self.trim_start_matches(|c| $0.contains(c))",
    kind="method",
    types=["str"],
    arity="1",
    status=FIXED,
    key=("str_method", "lstrip"),
    emits="$self.trim_start()",
    notes="chars argument dropped by py2many.",
)
e(
    "str.rstrip",
    "$self.trim_end()",
    kind="method",
    types=["str"],
    arity="0",
    key=("str_method", "rstrip"),
    notes=_WS,
)
e(
    "str.rstrip",
    "$self.trim_end_matches(|c| $0.contains(c))",
    kind="method",
    types=["str"],
    arity="1",
    status=FIXED,
    key=("str_method", "rstrip"),
    emits="$self.trim_end()",
    notes="chars argument dropped by py2many.",
)
e(
    "str.split",
    "$self.split_whitespace().collect::<Vec<&str>>()",
    kind="method",
    types=["str"],
    arity="0",
    key=("str_method", "split"),
    emits="$self.split_whitespace().collect::<Vec<&str>>()",
    notes="Splits on runs of whitespace and drops empty fields, like Python's no-arg "
    "split. " + _WS + " Returns borrowed pieces; use .map(String::from) when the "
    "result outlives the receiver.",
)
e(
    "str.split",
    "$self.split($0).collect::<Vec<&str>>()",
    kind="method",
    types=["str"],
    arity="1",
    key=("str_method", "split"),
    notes="Same fields as Python for a non-empty separator ('a,b,,'.split(',') has a "
    "trailing empty field in both). Python raises ValueError for an empty "
    "separator; Rust splits between every char (verified: ['', 'a', 'b', '']).",
)
e(
    "str.split",
    "$self.splitn(($1 + 1) as usize, $0).collect::<Vec<&str>>()",
    kind="method",
    types=["str"],
    arity="2 (maxsplit >= 0)",
    status=FIXED,
    key=("str_method", "split"),
    emits="$self.split($0)...",
    notes="Verified: py2many ignores maxsplit. maxsplit=-1 means unlimited and must "
    "use the 1-arg form.",
)
e(
    "str.rsplit",
    "$self.rsplitn(($1 + 1) as usize, $0).collect::<Vec<&str>>().into_iter().rev().collect::<Vec<_>>()",
    kind="method",
    types=["str"],
    arity="2",
    status=FIXED,
    notes="rsplitn yields pieces right-to-left; Python returns them left-to-right. "
    "py2many only annotates the result type of rsplit and has no emission rule.",
)
e(
    "str.splitlines",
    "p2r::str_splitlines(&$self)",
    kind="method",
    types=["str"],
    arity="0",
    status=NRH,
    helper="str_splitlines",
    notes="Python splits on \\n \\r \\r\\n \\v \\f \\x1c-\\x1e \\x85 \\u2028 \\u2029; "
    "str::lines splits only on \\n and \\r\\n (verified: one piece for "
    "'a\\u2028b\\x0bc').",
)
e(
    "str.join",
    "$0.join($self)",
    kind="method",
    types=["str"],
    arity="1",
    emits="$0.join($self)  [only when the separator is a string literal]",
    notes="$self is the separator, $0 the list. Elements must already be str. py2many's rewriter fires only for a literal "
    "separator; `sep.join(xs)` with a variable separator is emitted verbatim.",
)
e(
    "str.replace",
    "$self.replace($0, $1)",
    kind="method",
    types=["str"],
    arity="2",
    key=("str_method", "replace"),
    emits="$self.replace($0, $1)",
    notes="'abc'.replace('', '-') is '-a-b-c-' in both.",
)
e(
    "str.replace",
    "$self.replacen($0, $1, $2 as usize)",
    kind="method",
    types=["str"],
    arity="3 (count >= 0)",
    status=FIXED,
    notes="py2many handles only 2 arguments; count=-1 means all.",
)
e(
    "str.find",
    "p2r::str_find(&$self, $0)",
    kind="method",
    types=["str"],
    arity="1",
    status=NRH,
    helper="str_find",
    key=("str_method", "find"),
    emits="$self.find($0).map(|i| i as i32).unwrap_or(-1)",
    notes="Verified: Rust find returns a BYTE offset; Python returns a code-point "
    "index ('héllo'.find('l') is 2 in Python and 3 in Rust). Inline "
    "equivalent: map the byte offset through s[..b].chars().count().",
)
e(
    "str.rfind",
    "p2r::str_rfind(&$self, $0)",
    kind="method",
    types=["str"],
    arity="1",
    status=NRH,
    helper="str_rfind",
)
e(
    "str.index",
    "p2r::str_index(&$self, $0)",
    kind="method",
    types=["str"],
    arity="1",
    status=NRH,
    helper="str_index",
    notes="Like find but raises ValueError.",
)
e(
    "str.count",
    "$self.matches($0).count() as i64",
    kind="method",
    types=["str"],
    arity="1",
    notes="Non-overlapping, like Python. 'abc'.count('') is 4 in both (verified).",
)
e(
    "str.startswith",
    "$self.starts_with($0)",
    kind="method",
    types=["str"],
    arity="1",
    key=("str_method", "startswith"),
    emits="$self.starts_with($0)",
    notes="A tuple argument ('a', 'b') needs [..].iter().any(|p| s.starts_with(p)); "
    "start/end arguments are unsupported by py2many.",
)
e(
    "str.endswith",
    "$self.ends_with($0)",
    kind="method",
    types=["str"],
    arity="1",
    key=("str_method", "endswith"),
    emits="$self.ends_with($0)",
    notes="See startswith.",
)
e(
    "str.capitalize",
    "{ let mut __c = $self.chars(); match __c.next() { Some(__f) => __f.to_uppercase().collect::<String>() + &__c.as_str().to_lowercase(), None => String::new() } }",
    kind="method",
    types=["str"],
    arity="0",
    key=("str_method", "capitalize"),
    emits="(same block expression)",
    notes="Python title-cases the first char (U+01C6 becomes U+01C5) rather than "
    "upper-casing it; only digraph letters differ.",
)
e(
    "str.isdigit",
    "p2r::str_isdigit(&$self)",
    kind="method",
    types=["str"],
    arity="0",
    status=NRH,
    helper="str_isdigit",
    key=("char_pred", "isdigit"),
    notes="Python's isdigit is true for Unicode digits such as '²' and Arabic-Indic "
    "digits (Python: '²'.isdigit() is True); is_ascii_digit is ASCII only "
    "(verified false). Empty string is False.",
)
e(
    "str.isalpha",
    "p2r::str_isalpha(&$self)",
    kind="method",
    types=["str"],
    arity="0",
    status=NRH,
    helper="str_isalpha",
    key=("char_pred", "isalpha"),
    notes="Python: category L*. Rust is_alphabetic is the Alphabetic property, which "
    "also includes letter numbers and some combining marks.",
)
e(
    "str.isalnum",
    "p2r::str_isalnum(&$self)",
    kind="method",
    types=["str"],
    arity="0",
    status=NRH,
    helper="str_isalnum",
    key=("char_pred", "isalnum"),
    notes="Python: isalpha or isdecimal or isdigit or isnumeric per char. Rust "
    "is_alphanumeric differs on some marks and numbers.",
)
e(
    "str.isspace",
    "(!$self.is_empty() && $self.chars().all(|c| c.is_whitespace()))",
    kind="method",
    types=["str"],
    arity="0",
    key=("char_pred", "isspace"),
    notes=_WS + " Empty string is False in Python.",
)
e(
    "str.isupper",
    "p2r::str_isupper(&$self)",
    kind="method",
    types=["str"],
    arity="0",
    status=NRH,
    helper="str_isupper",
    key=("char_pred", "isupper"),
    emits="!$self.is_empty() && $self.chars().all(|c| c.is_uppercase())",
    notes="Python requires at least one cased char and ignores uncased ones: "
    "'A1'.isupper() is True. py2many's all-chars test gives False "
    "(verified: 'A1'.chars().all(char::is_uppercase) is false).",
)
e(
    "str.islower",
    "p2r::str_islower(&$self)",
    kind="method",
    types=["str"],
    arity="0",
    status=NRH,
    helper="str_islower",
    key=("char_pred", "islower"),
    emits="!$self.is_empty() && $self.chars().all(|c| c.is_lowercase())",
    notes="Same cased-char rule as isupper.",
)
e(
    "str.isnumeric",
    "p2r::str_isnumeric(&$self)",
    kind="method",
    types=["str"],
    arity="0",
    status=NRH,
    helper="str_isnumeric",
)
e(
    "str.isdecimal",
    "p2r::str_isdecimal(&$self)",
    kind="method",
    types=["str"],
    arity="0",
    status=NRH,
    helper="str_isdecimal",
)
e(
    "str.isidentifier",
    "p2r::str_isidentifier(&$self)",
    kind="method",
    types=["str"],
    arity="0",
    status=NRH,
    helper="str_isidentifier",
)
e(
    "str.istitle",
    "p2r::str_istitle(&$self)",
    kind="method",
    types=["str"],
    arity="0",
    status=NRH,
    helper="str_istitle",
)
e(
    "str.isascii",
    "$self.is_ascii()",
    kind="method",
    types=["str"],
    arity="0",
    notes="isascii('') is True in both.",
)
e(
    "str.removeprefix",
    "$self.strip_prefix($0).unwrap_or($self)",
    kind="method",
    types=["str"],
    arity="1",
)
e(
    "str.removesuffix",
    "$self.strip_suffix($0).unwrap_or($self)",
    kind="method",
    types=["str"],
    arity="1",
)
e(
    "str.partition",
    'match $self.split_once($0) { Some((a, b)) => (a, $0, b), None => ($self, "", "") }',
    kind="method",
    types=["str"],
    arity="1",
    notes="Python always returns a 3-tuple; split_once returns Option.",
)
e(
    "str.ljust",
    'format!("{:<1$}", $self, $0 as usize)',
    kind="method",
    types=["str"],
    arity="1",
    notes="Width counts chars in both languages. A custom fill char needs a helper.",
)
e("str.rjust", 'format!("{:>1$}", $self, $0 as usize)', kind="method", types=["str"], arity="1")
e(
    "str.center",
    "p2r::str_center(&$self, $0)",
    kind="method",
    types=["str"],
    arity="1",
    status=NRH,
    helper="str_center",
    notes="Python puts the extra pad on the LEFT when the width is odd "
    "('ab'.center(5) is '  ab '); Rust `{:^5}` puts it on the right "
    "(verified ' ab  ').",
)
e(
    "str.zfill",
    "p2r::str_zfill(&$self, $0)",
    kind="method",
    types=["str"],
    arity="1",
    status=NRH,
    helper="str_zfill",
    notes="Pads after a leading sign.",
)
e(
    "str.title",
    "p2r::str_title(&$self)",
    kind="method",
    types=["str"],
    arity="0",
    status=NRH,
    helper="str_title",
    notes="Word-boundary rules differ ('they're').",
)
e(
    "str.swapcase",
    "p2r::str_swapcase(&$self)",
    kind="method",
    types=["str"],
    arity="0",
    status=NRH,
    helper="str_swapcase",
)
e(
    "str.encode",
    "$self.as_bytes().to_vec()",
    kind="method",
    types=["str"],
    arity="0-1",
    notes="Default encoding is utf-8; other encodings need a helper.",
)
e(
    "bytes.decode",
    'String::from_utf8($self).expect("invalid utf-8")',
    kind="method",
    types=["bytes"],
    arity="0-1",
    notes="errors='strict' raises UnicodeDecodeError; errors='replace' is String::from_utf8_lossy.",
)
e(
    "str.format",
    "",
    kind="method",
    types=["str"],
    arity="*",
    status="unsupported",
    notes="Translate a literal template to format! at compile time.",
)

# --- list methods ------------------------------------------------------------

e(
    "list.append",
    "$self.push($0);",
    kind="method",
    types=["list"],
    arity="1",
    source="pyrs/transpiler.py:visit_Attribute",
    emits="push (visit_Attribute renames append only when is_list "
    "can prove the receiver is a list)",
    notes="py2many renames by inspecting how the receiver was assigned; a receiver "
    "that came from a function call is missed.",
)
e("list.extend", "$self.extend($0.iter().cloned());", kind="method", types=["list"], arity="1")
e(
    "list.insert",
    "p2r::list_insert(&mut $self, $0, $1);",
    kind="method",
    types=["list"],
    arity="2",
    status=NRH,
    helper="list_insert",
    notes="Python clamps the index into 0..=len and accepts negatives; Vec::insert "
    "panics when the index is past len.",
)
e("list.pop", '$self.pop().expect("pop from empty list")', kind="method", types=["list"], arity="0")
e(
    "list.pop",
    "p2r::list_pop_at(&mut $self, $0)",
    kind="method",
    types=["list"],
    arity="1",
    status=NRH,
    helper="list_pop_at",
    notes="Negative index support.",
)
e(
    "list.remove",
    '{ let __i = $self.iter().position(|e| e == &$0).expect("list.remove(x): x not in list"); $self.remove(__i); }',
    kind="method",
    types=["list"],
    arity="1",
)
e(
    "list.index",
    '$self.iter().position(|e| e == &$0).expect("x not in list") as i64',
    kind="method",
    types=["list"],
    arity="1",
)
e(
    "list.count",
    "$self.iter().filter(|e| **e == $0).count() as i64",
    kind="method",
    types=["list"],
    arity="1",
)
e("list.reverse", "$self.reverse();", kind="method", types=["list"], arity="0")
e(
    "list.sort",
    "$self.sort();",
    kind="method",
    types=["list[int]", "list[str]"],
    arity="0",
    notes="Verified: py2many binds list literals as immutable references and detects "
    "mutation only through `.append`, so `ys.sort()` gets no `mut` and does not "
    "compile.",
)
e("list.sort", "$self.sort_by_cached_key($key);", kind="method", types=["list"], arity="0+key")
e("list.copy", "$self.clone()", kind="method", types=["list"], arity="0")
e("list.clear", "$self.clear();", kind="method", types=["list"], arity="0")

# --- dict methods ------------------------------------------------------------

e(
    "dict.get",
    "$self.get(&$0).cloned()",
    kind="method",
    types=["dict"],
    arity="1",
    crates=INDEXMAP,
    notes="Returns Option<V>. Verified: py2many passes `d.get(k, 0)` through unchanged.",
)
e(
    "dict.get",
    "$self.get(&$0).cloned().unwrap_or($1)",
    kind="method",
    types=["dict"],
    arity="2",
    crates=INDEXMAP,
)
e("dict.keys", "$self.keys()", kind="method", types=["dict"], arity="0", crates=INDEXMAP)
e("dict.values", "$self.values()", kind="method", types=["dict"], arity="0", crates=INDEXMAP)
e(
    "dict.items",
    "$self.iter()",
    kind="method",
    types=["dict"],
    arity="0",
    crates=INDEXMAP,
    emits="$self.items()",
    notes="Verified: py2many emits `d.items()` verbatim, which does not exist on "
    "HashMap. Yields (&K, &V).",
)
e(
    "dict.setdefault",
    "$self.entry($0).or_insert($1)",
    kind="method",
    types=["dict"],
    arity="2",
    crates=INDEXMAP,
)
e(
    "dict.pop",
    '$self.shift_remove(&$0).expect("KeyError")',
    kind="method",
    types=["dict"],
    arity="1",
    crates=INDEXMAP,
)
e(
    "dict.pop",
    "$self.shift_remove(&$0).unwrap_or($1)",
    kind="method",
    types=["dict"],
    arity="2",
    crates=INDEXMAP,
)
e(
    "dict.popitem",
    '$self.pop().expect("popitem(): dictionary is empty")',
    kind="method",
    types=["dict"],
    arity="0",
    crates=INDEXMAP,
    notes="LIFO, like Python 3.7+.",
)
e(
    "dict.update",
    "$self.extend($0.iter().map(|(k, v)| (k.clone(), v.clone())));",
    kind="method",
    types=["dict"],
    arity="1",
    crates=INDEXMAP,
    notes="Clones so the argument stays usable, as in Python.",
)
e("dict.clear", "$self.clear();", kind="method", types=["dict"], arity="0", crates=INDEXMAP)
e("dict.copy", "$self.clone()", kind="method", types=["dict"], arity="0", crates=INDEXMAP)
e(
    "dict comprehension",
    "$0.into_iter().map(|($k, $v)| ($key, $value)).collect::<IndexMap<_, _>>()",
    kind="syntax",
    arity="*",
    crates=INDEXMAP,
    imports=("indexmap::IndexMap",),
    emits="<not implemented: AstNotImplementedError>",
    notes="py2many raises 'dict comprehension not implemented' for any dict "
    "comprehension; list comprehensions are handled only for the first "
    "generator and the first `if` (verified: a second `if` and a second `for` "
    "are dropped).",
)
e(
    "dict | dict",
    "{ let mut m = $0.clone(); m.extend($1.clone()); m }",
    kind="operator",
    types=["dict"],
    arity="2",
    crates=INDEXMAP,
)

# --- set methods -------------------------------------------------------------

_HS = ("std::collections::HashSet",)
e("set.add", "$self.insert($0);", kind="method", types=["set"], arity="1", imports=_HS)
e(
    "set.remove",
    'assert!($self.remove(&$0), "KeyError");',
    kind="method",
    types=["set"],
    arity="1",
    imports=_HS,
    notes="remove() raises KeyError when absent.",
)
e("set.discard", "$self.remove(&$0);", kind="method", types=["set"], arity="1", imports=_HS)
e(
    "set.union",
    "$self.union(&$0).cloned().collect::<HashSet<_>>()",
    kind="method",
    types=["set"],
    arity="1",
    imports=_HS,
)
e(
    "set.intersection",
    "$self.intersection(&$0).cloned().collect::<HashSet<_>>()",
    kind="method",
    types=["set"],
    arity="1",
    imports=_HS,
)
e(
    "set.difference",
    "$self.difference(&$0).cloned().collect::<HashSet<_>>()",
    kind="method",
    types=["set"],
    arity="1",
    imports=_HS,
)
e("set.issubset", "$self.is_subset(&$0)", kind="method", types=["set"], arity="1", imports=_HS)
e(
    "set.update",
    "$self.extend($0.iter().cloned());",
    kind="method",
    types=["set"],
    arity="1",
    imports=_HS,
)
e(
    "set.pop",
    "p2r::set_pop(&mut $self)",
    kind="method",
    types=["set"],
    arity="0",
    status=NRH,
    helper="set_pop",
    imports=_HS,
    notes="Python removes an arbitrary element; the choice cannot match CPython.",
)

# --- format specs (f-strings, str.format, % formatting) ---------------------

e(
    "f-string {x}",
    'format!("{}", $0)',
    kind="format",
    types=["int", "str"],
    arity="1",
    emits='vec![&x.to_string(), ...].join("")  (FStringJoinRewriter)',
    notes="Verified: py2many lowers f-strings to str() joins and DROPS format specs "
    'and conversions (f"{x:.2f} {n!r}" becomes x.to_string() + n.to_string()).',
)
e(
    "f-string {x} (float)",
    'format!("{}", p2r::float_repr($0))',
    kind="format",
    types=["float"],
    arity="1",
    status=NRH,
    helper="float_repr",
)
e(
    "format-spec :.Nf",
    'format!("{:.N}", $0)',
    kind="format",
    types=["float"],
    arity="1",
    notes="Both round the exact binary value half to even: 0.125 formats to '0.12' in "
    "each (verified). N must be a literal.",
)
e(
    "format-spec :N / :<N / :>N / :^N",
    'format!("{:>N}", $0)',
    kind="format",
    types=["str", "int"],
    arity="1",
    notes="Width, fill and alignment syntax matches Python ('{:*^10}'). Python's "
    "default for numbers is right-aligned and for str is left-aligned; Rust "
    "uses the same defaults. '^' puts the extra pad on the right in Rust but "
    "on the left in Python when it is odd.",
)
e("format-spec :0Nd", 'format!("{:0N}", $0)', kind="format", types=["int"], arity="1")
e("format-spec :+d", 'format!("{:+}", $0)', kind="format", types=["int", "float"], arity="1")
e(
    "format-spec :x / :b / :o",
    'format!("{:x}", $0)',
    kind="format",
    types=["int"],
    arity="1",
    status=NRH,
    helper="fmt_radix_signed",
    notes="Fine for non-negative values; a negative i64 prints two's complement in "
    "Rust (verified) and `-ff` in Python.",
)
e(
    "format-spec :,",
    "p2r::fmt_thousands($0)",
    kind="format",
    types=["int"],
    arity="1",
    status=NRH,
    helper="fmt_thousands",
    notes="No Rust equivalent.",
)
e(
    "format-spec :e",
    "p2r::fmt_exp($0, N)",
    kind="format",
    types=["float"],
    arity="1",
    status=NRH,
    helper="fmt_exp",
    notes="Python '1.000000e+00'; Rust {:e} gives '1e0'.",
)
e(
    "format-spec :%",
    "p2r::fmt_percent($0, N)",
    kind="format",
    types=["float"],
    arity="1",
    status=NRH,
    helper="fmt_percent",
)
e(
    "format-spec :g",
    "p2r::fmt_general($0, N)",
    kind="format",
    types=["float"],
    arity="1",
    status=NRH,
    helper="fmt_general",
)
e(
    "conversion !r",
    "p2r::py_repr(&$0)",
    kind="format",
    types=["str", "any"],
    arity="1",
    status=NRH,
    helper="py_repr",
    notes="Rust {:?} always uses double quotes and \\u{..} escapes; Python picks the "
    "quote style and escapes differently.",
)
e(
    "conversion !s",
    "$0.py_str()",
    kind="format",
    types=["any"],
    arity="1",
    status=NRH,
    helper="PyStr",
)

# --- type mapping -------------------------------------------------------------

e(
    "int",
    "i64",
    kind="type",
    key=("type", "int"),
    notes="py2many maps int to i32, which silently truncates values the Python "
    "program handles (and combines with its width-widening casts).",
)
e("float", "f64", kind="type", key=("type", "float"))
e("bool", "bool", kind="type", key=("type", "bool"))
e(
    "str",
    "String",
    kind="type",
    key=("type", "str"),
    emits="&str",
    notes="py2many maps every str to &str, including owned results, which produces "
    "dangling-borrow signatures like `-> &str { &x.to_string() }`. Use &str for "
    "borrowed parameters and String for owned values.",
)
e("bytes", "Vec<u8>", kind="type", key=("type", "bytes"), emits="&[u8]")
for _py, _rs in (
    ("c_int8", "i8"),
    ("c_int16", "i16"),
    ("c_int32", "i32"),
    ("c_int64", "i64"),
    ("c_uint8", "u8"),
    ("c_uint16", "u16"),
    ("c_uint32", "u32"),
    ("c_uint64", "u64"),
):
    e(
        f"ctypes.{_py}",
        _rs,
        kind="type",
        key=("type", _py),
        notes="py2many dialect for fixed-width ints.",
    )
e("list[T]", "Vec<$T>", kind="type", key=("container", "List"))
e(
    "dict[K, V]",
    "IndexMap<$K, $V>",
    kind="type",
    key=("container", "Dict"),
    crates=INDEXMAP,
    imports=("indexmap::IndexMap",),
    emits="HashMap",
    notes="HashMap iteration order is random per process; Python dicts preserve "
    "insertion order and programs print or serialise them.",
)
e(
    "set[T]",
    "HashSet<$T>",
    kind="type",
    key=("container", "Set"),
    imports=("std::collections::HashSet",),
)
e("Optional[T]", "Option<$T>", kind="type", key=("container", "Optional"))
e("tuple[A, B]", "($A, $B)", kind="type")
e("None", "()", kind="type", notes="Return type of a function without a return value.")
e(
    "Any",
    "",
    kind="type",
    status="unsupported",
    notes="Verified: py2many silently maps Any to the inference placeholder `_`, "
    "which is not valid in a signature.",
)
e("Callable[[A], R]", "impl Fn($A) -> $R", kind="type", notes="Use Box<dyn Fn> in struct fields.")
e(
    "Union[A, B]",
    "$Enum",
    kind="type",
    status=NRH,
    helper="union-enum",
    emits="Union[A,B]  (leaked into the signature text)",
    notes="Verified: py2many merges differing return types into the literal text "
    "`Union[int,i32]` inside the Rust signature. Generate an enum per distinct "
    "union.",
)
e("complex", "num_complex::Complex64", kind="type", crates=("num-complex",))
e("Result", "Result", kind="type", key=("container", "Result"))
e("typing.Iterator[T]", "impl Iterator<Item = $T>", kind="type")

# unreviewed fallbacks are appended automatically (see build_entries).

# ---------------------------------------------------------------------------
# Helper catalog
# ---------------------------------------------------------------------------

HELPERS: dict[str, tuple[str, str]] = {
    "str_len": ("fn(&str) -> i64", "Number of Unicode code points."),
    "float_repr": (
        "fn(f64) -> String",
        "Python repr/str of a float: shortest round-trip digits, exponent form outside 1e-4..1e16, `inf`, `nan`.",
    ),
    "py_repr": (
        "fn<T: PyRepr>(&T) -> String",
        "Python repr() of str, numbers, bool, None, list, dict, set, tuple.",
    ),
    "print_args": (
        "macro print_args!(expr, ...) / print_args_sep!(sep, expr, ...)",
        "print() of several heterogeneous arguments: each formatted like str(), joined by sep (default a space), newline at the end.",
    ),
    "PyStr": (
        "trait PyStr { fn py_str(&self) -> String }",
        "Python str() of any supported value (bool -> True, None, float repr).",
    ),
    "int_from_str": (
        "fn(&str) -> i64",
        "int(s): strip, sign, `_` separators; panic with ValueError text.",
    ),
    "int_from_str_radix": ("fn(&str, u32) -> i64", "int(s, base) including base 0 and prefixes."),
    "float_to_int": (
        "fn(f64) -> i64",
        "int(x): trunc toward zero; ValueError on nan, OverflowError on inf/out of range.",
    ),
    "float_from_str": ("fn(&str) -> f64", "float(s): whitespace, `_`, inf/nan spellings."),
    "truthy": ("fn<T: Truthy>(&T) -> bool", "Python truth value."),
    "round_half_even": ("fn(f64) -> i64", "round(x): half to even, error on nan/inf."),
    "round_ndigits": (
        "fn(f64, i64) -> f64",
        "round(x, n) correctly rounded on the exact binary value.",
    ),
    "round_ndigits_int": ("fn(i64, i64) -> i64", "round(int, negative n), half to even."),
    "min_f64": ("fn(f64, f64) -> f64", "Python min(a, b): `b if b < a else a`."),
    "max_f64": ("fn(f64, f64) -> f64", "Python max(a, b): `b if b > a else a`."),
    "iter_min_f64": (
        "fn(impl Iterator<Item = f64>) -> f64",
        "min over an iterable of floats with Python's scan semantics; ValueError when empty.",
    ),
    "iter_max_f64": ("fn(impl Iterator<Item = f64>) -> f64", "max over an iterable of floats."),
    "max_by_key_first": (
        "fn<T, K: Ord>(impl Iterator<Item = T>, impl Fn(&T) -> K) -> T",
        "max(key=) returning the FIRST maximal element.",
    ),
    "sum_f64": (
        "fn(impl Iterator<Item = f64>) -> f64",
        "sum() of floats: Neumaier compensated summation as in CPython 3.12+.",
    ),
    "range3": (
        "fn(i64, i64, i64) -> impl Iterator<Item = i64>",
        "range(a, b, step) with dynamic step; step 0 raises ValueError.",
    ),
    "input": ("fn(&str) -> String", "input(): prompt, flush, strip newline, EOFError."),
    "chr": ("fn(i64) -> String", "chr(n); ValueError out of range."),
    "ord": ("fn(&str) -> i64", "ord(s); TypeError unless exactly one code point."),
    "hex": ("fn(i64) -> String", "hex() with sign and 0x prefix."),
    "bin": ("fn(i64) -> String", "bin() with sign and 0b prefix."),
    "oct": ("fn(i64) -> String", "oct() with sign and 0o prefix."),
    "divmod": ("fn<T: PyNum>(T, T) -> (T, T)", "Floor division and modulo together."),
    "int_pow": ("fn(i64, i64) -> i64", "a ** b for non-negative b with overflow check."),
    "pow_mod": ("fn(i64, i64, i64) -> i64", "pow(a, b, m)."),
    "float_pow": ("fn(f64, f64) -> f64", "a ** b with Python's error cases."),
    "sorted_f64": ("fn(&[f64]) -> Vec<f64>", "Stable sort by Python's `<` on floats."),
    "perf_counter": ("fn() -> f64", "Monotonic seconds since a process-wide anchor."),
    "random_seed": ("fn(i64)", "Seed MT19937 as CPython does."),
    "random_random": ("fn() -> f64", "random.random() from MT19937."),
    "random_randint": ("fn(i64, i64) -> i64", "random.randint(a, b), inclusive."),
    "random_choice": ("fn<T: Clone>(&[T]) -> T", "random.choice()."),
    "gcd": ("fn(i64, i64) -> i64", "math.gcd."),
    "lcm": ("fn(i64, i64) -> i64", "math.lcm."),
    "factorial": ("fn(i64) -> i64", "math.factorial with overflow check."),
    "comb": ("fn(i64, i64) -> i64", "math.comb."),
    "perm": ("fn(i64, i64) -> i64", "math.perm."),
    "isqrt": ("fn(i64) -> i64", "math.isqrt, exact."),
    "fsum": ("fn(impl Iterator<Item = f64>) -> f64", "math.fsum: exactly rounded."),
    "isclose": ("fn(f64, f64) -> bool", "math.isclose with default tolerances."),
    "int_add": ("fn(i64, i64) -> i64", "Checked add; panics with an overflow message."),
    "int_sub": ("fn(i64, i64) -> i64", "Checked subtract."),
    "int_mul": ("fn(i64, i64) -> i64", "Checked multiply."),
    "truediv": ("fn(f64, f64) -> f64", "a / b raising ZeroDivisionError on zero divisor."),
    "floordiv": (
        "fn(i64, i64) -> i64",
        "a // b: floor, ZeroDivisionError. q = a / b; if a % b != 0 && (a < 0) != (b < 0) { q - 1 }.",
    ),
    "floordiv_f64": (
        "fn(f64, f64) -> f64",
        "Float floor division as CPython computes it (via fmod), not floor(a / b).",
    ),
    "mod_floor": (
        "fn(i64, i64) -> i64",
        "a % b with the divisor's sign. r = a % b; if r != 0 && (r < 0) != (b < 0) { r + b }.",
    ),
    "fmod_py": ("fn(f64, f64) -> f64", "Python float %: divisor's sign, ZeroDivisionError."),
    "shl": ("fn(i64, i64) -> i64", "a << n with ValueError on n < 0 and overflow check."),
    "shr": ("fn(i64, i64) -> i64", "a >> n; n >= 64 gives 0 or -1."),
    "index": (
        "fn(usize, i64) -> usize",
        "Normalise a possibly negative index; panic with IndexError text.",
    ),
    "str_char_at": ("fn(&str, i64) -> String", "s[i] by code point with negative index."),
    "slice": (
        "fn<T: Clone>(&[T], Option<i64>, Option<i64>) -> Vec<T>",
        "Python slice with clamping and negative bounds.",
    ),
    "slice_step": (
        "fn<T: Clone>(&[T], Option<i64>, Option<i64>, i64) -> Vec<T>",
        "Extended slice; step 0 raises ValueError.",
    ),
    "str_slice": ("fn(&str, Option<i64>, Option<i64>) -> String", "Slice by code points."),
    "list_set": ("fn<T>(&mut [T], i64, T)", "xs[i] = v with negative index."),
    "list_del": ("fn<T>(&mut Vec<T>, i64) -> T", "del xs[i] with negative index."),
    "list_insert": ("fn<T>(&mut Vec<T>, i64, T)", "xs.insert(i, v) with clamping."),
    "list_pop_at": ("fn<T>(&mut Vec<T>, i64) -> T", "xs.pop(i) with negative index."),
    "str_repeat": ("fn(&str, i64) -> String", "s * n; negative n gives empty."),
    "list_repeat": ("fn<T: Clone>(&[T], i64) -> Vec<T>", "xs * n; negative n gives empty."),
    "str_find": ("fn(&str, &str) -> i64", "str.find returning a code-point index or -1."),
    "str_rfind": ("fn(&str, &str) -> i64", "str.rfind."),
    "str_index": ("fn(&str, &str) -> i64", "str.index, ValueError if absent."),
    "str_splitlines": ("fn(&str) -> Vec<String>", "str.splitlines with Python's boundary set."),
    "str_isdigit": (
        "fn(&str) -> bool",
        "str.isdigit via Unicode Numeric_Type=Digit/Decimal tables.",
    ),
    "str_isalpha": ("fn(&str) -> bool", "str.isalpha: general category L*."),
    "str_isalnum": ("fn(&str) -> bool", "str.isalnum."),
    "str_isupper": ("fn(&str) -> bool", "At least one cased char and no lowercase."),
    "str_islower": ("fn(&str) -> bool", "At least one cased char and no uppercase."),
    "str_isnumeric": ("fn(&str) -> bool", "str.isnumeric."),
    "str_isdecimal": ("fn(&str) -> bool", "str.isdecimal."),
    "str_isidentifier": ("fn(&str) -> bool", "str.isidentifier (XID_Start/XID_Continue)."),
    "str_istitle": ("fn(&str) -> bool", "str.istitle."),
    "str_center": ("fn(&str, i64) -> String", "str.center with Python's odd-pad rule."),
    "str_zfill": ("fn(&str, i64) -> String", "str.zfill, sign-aware."),
    "str_title": ("fn(&str) -> String", "str.title."),
    "str_swapcase": ("fn(&str) -> String", "str.swapcase."),
    "set_pop": (
        "fn<T: Clone + Eq + Hash>(&mut HashSet<T>) -> T",
        "set.pop(); KeyError when empty.",
    ),
    "fmt_radix_signed": (
        "fn(i64, char) -> String",
        "Format as x/b/o with a leading minus for negatives.",
    ),
    "fmt_thousands": ("fn(i64) -> String", "Format spec ','."),
    "fmt_exp": ("fn(f64, usize) -> String", "Format spec 'e'."),
    "fmt_percent": ("fn(f64, usize) -> String", "Format spec '%'."),
    "fmt_general": ("fn(f64, usize) -> String", "Format spec 'g'."),
    "union-enum": (
        "generated enum",
        "One enum per distinct Union, with From impls and match-based isinstance.",
    ),
}

STATUSES = {
    "direct": "faithful for the stated types; caveats (if any) are edge cases listed in notes",
    "corrected": "py2many has a mapping but it is wrong or lossy; the template here replaces it",
    "needs-runtime-helper": "no faithful inline Rust; call the named helper from the runtime crate",
    "compile-time": "resolved during transpilation, no runtime code",
    "unsupported": "reject loudly; py2many's output is not usable",
    "unreviewed": "present in this py2many version but not yet reviewed (re-mine produced it)",
}


# ---------------------------------------------------------------------------
# 3. Building the TOML
# ---------------------------------------------------------------------------


def toml_str(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)


def toml_list(items) -> str:
    return "[" + ", ".join(toml_str(i) for i in items) + "]"


def build_entries(facts: dict) -> tuple[list[dict], list[str]]:
    warnings: list[str] = []
    claimed: set[tuple[str, str]] = set()
    out: list[dict] = []
    for ent in ENTRIES:
        ent = dict(ent)
        key = ent.pop("key")
        explicit_emits = ent.pop("emits")
        ent["origin"] = "original"
        given_source = ent["source"]
        ent["source"] = given_source or "python2rust (py2many has no mapping)"
        ent["py2many_emits"] = ""
        if key is not None:
            table, name = key
            claimed.add(key)
            got = facts_emits(facts, key)
            if got is None:
                warnings.append(
                    f"curated entry {ent['python']!r} links {table}:{name!r}, which "
                    f"is absent from this py2many version"
                )
                ent["notes"] += " [py2many symbol no longer present in the mined version.]"
            else:
                ent["origin"] = "py2many"
                ent["source"] = f"{FACT_SOURCES[table]}[{name!r}]"
                ent["py2many_emits"] = explicit_emits or got
        elif explicit_emits:
            ent["origin"] = "py2many"
            ent["source"] = given_source or "py2many (see py2many_emits)"
            ent["py2many_emits"] = explicit_emits
        if ent["status"] == NRH and ent["helper"] not in HELPERS:
            raise SystemExit(f"entry {ent['python']!r}: unknown helper {ent['helper']!r}")
        if ent["status"] == NRH and not ent["notes"]:
            ent["notes"] = f"See helper `{ent['helper']}` in [[helper]] for the exact semantics."
        if ent["status"] not in STATUSES:
            raise SystemExit(f"entry {ent['python']!r}: unknown status {ent['status']!r}")
        out.append(ent)

    # py2many keys nobody reviewed: write stubs so a re-mine surfaces them.
    for table in ("small", "dispatch", "func", "str_method", "char_pred", "symbol"):
        for name in facts[table]:
            if (table, name) in claimed:
                continue
            em = facts_emits(facts, (table, name))
            out.append(
                dict(
                    python=name,
                    kind="operator" if table == "symbol" else "function",
                    types=[],
                    arity="",
                    rust="",
                    status="unreviewed",
                    helper="",
                    imports=[],
                    crates=[],
                    min_rust="",
                    origin="py2many",
                    source=f"{FACT_SOURCES[table]}[{name!r}]",
                    py2many_emits=em or "",
                    notes="Not reviewed. Do not use the py2many emission as-is.",
                )
            )
            warnings.append(f"unreviewed py2many key {table}:{name!r}")
    return out, warnings


def keyword_table(facts: dict) -> dict:
    strict = [
        "as",
        "break",
        "const",
        "continue",
        "crate",
        "else",
        "enum",
        "extern",
        "false",
        "fn",
        "for",
        "if",
        "impl",
        "in",
        "let",
        "loop",
        "match",
        "mod",
        "move",
        "mut",
        "pub",
        "ref",
        "return",
        "self",
        "Self",
        "static",
        "struct",
        "super",
        "trait",
        "true",
        "type",
        "unsafe",
        "use",
        "where",
        "while",
        "async",
        "await",
        "dyn",
    ]
    reserved = [
        "abstract",
        "become",
        "box",
        "do",
        "final",
        "macro",
        "override",
        "priv",
        "typeof",
        "unsized",
        "virtual",
        "yield",
        "try",
        "gen",
    ]
    rust_all = sorted(set(strict + reserved))
    py_kw = set(keyword.kwlist) | set(getattr(keyword, "softkwlist", []))
    # Python hard keywords can never be identifiers; soft keywords (match, type,
    # case, _) can, so they stay in the collision set.
    collide = [k for k in rust_all if k not in set(keyword.kwlist)]
    covered = sorted(facts["keywords"])
    return {
        "rust_reserved": rust_all,
        "collides_with_python_identifiers": collide,
        "py2many_covered": covered,
        "py2many_missing": sorted(set(collide) - set(covered)),
        "cannot_be_raw_identifier": ["crate", "self", "Self", "super"],
        "python_soft_keywords": sorted(py_kw - set(keyword.kwlist)),
    }


def write_toml(path: Path, entries: list[dict], facts: dict) -> None:
    lines: list[str] = []
    w = lines.append
    w("# GENERATED by tools/mine_py2many.py -- do not edit by hand; edit CURATED in the script.")
    w("# Mined from py2many (MIT). See NOTICE at the repository root.")
    w("")
    w(f"schema_version = {SCHEMA_VERSION}")
    w("")
    w("[meta]")
    w('source_project = "py2many"')
    w(f"source_version = {toml_str(facts['version'])}")
    w('source_license = "MIT"')
    w('source_url = "https://github.com/py2many/py2many"')
    w('int_policy = "Python int maps to i64 here (py2many: i32)."')
    w(
        'placeholders = "$0..$9 arguments, $self receiver, $args all arguments comma-joined, $T element type, other $name = keyword argument or generated name"'
    )
    w(
        'runtime_crate = "p2r (placeholder name for the python2rust runtime helper crate; helpers listed in [[helper]])"'
    )
    w("")
    w("[status_values]")
    for k, v in STATUSES.items():
        w(f"{k} = {toml_str(v)}")
    w("")
    kw = keyword_table(facts)
    w("[keywords]")
    for k, v in kw.items():
        w(f"{k} = {toml_list(v)}")
    w("")
    w("[width_rank]")
    w("# py2many's numeric widening order (pyrs/inference.py:RUST_WIDTH_RANK). Reference only:")
    w("# it is the mechanism behind i8 + i8 -> i16, which we do not copy.")
    for k, v in facts["width_rank"].items():
        w(f"{k} = {v}")
    w("")
    fields = [
        "python",
        "kind",
        "types",
        "arity",
        "rust",
        "status",
        "helper",
        "imports",
        "crates",
        "min_rust",
        "origin",
        "source",
        "py2many_emits",
        "notes",
    ]
    for ent in entries:
        w("[[builtin]]")
        for f in fields:
            v = ent[f]
            if f in ("types", "imports", "crates"):
                if v:
                    w(f"{f} = {toml_list(v)}")
            elif f in ("helper", "min_rust", "arity", "py2many_emits", "notes", "rust"):
                if v or f == "rust":
                    w(f"{f} = {toml_str(v)}")
            else:
                w(f"{f} = {toml_str(v)}")
        w("")
    used = {e_["helper"] for e_ in entries if e_["helper"]}
    for name, (sig, sem) in HELPERS.items():
        if name not in used:
            continue
        w("[[helper]]")
        w(f"name = {toml_str(name)}")
        w(f"signature = {toml_str(sig)}")
        w(f"semantics = {toml_str(sem)}")
        w("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


# ---------------------------------------------------------------------------
# 4. Validation
# ---------------------------------------------------------------------------

PLACEHOLDER = re.compile(r"\$([A-Za-z_]\w*|\d)")


def _sub(template: str) -> str:
    def repl(m: re.Match) -> str:
        n = m.group(1)
        if n == "args":
            return "a0, a1"
        if n == "self":
            return "recv"
        if n == "T":
            return "i64"
        return f"p{n}" if n.isdigit() else f"p_{n}"

    return PLACEHOLDER.sub(repl, template)


def rustfmt_parses(code: str, rustfmt: str) -> tuple[bool, str]:
    with tempfile.TemporaryDirectory() as td:
        r = subprocess.run(
            [rustfmt, "--edition", "2021", "--emit", "stdout"],
            input=code,
            capture_output=True,
            text=True,
            cwd=td,
            timeout=60,
        )
    if r.returncode == 0:
        return True, ""
    first = next((ln for ln in r.stderr.splitlines() if ln.startswith("error")), r.stderr[:200])
    return False, first.strip()[:200]


def check_templates(entries: list[dict], rustfmt: str) -> list[str]:
    bad = []
    for ent in entries:
        if not ent["rust"] or ent["kind"] == "type":
            continue
        body = _sub(ent["rust"])
        candidates = [
            f"fn f() {{ let _ = {body}; }}",
            f"fn f() {{ {body} }}",
            f"fn f() {{ {body}; }}",
        ]
        if not any(rustfmt_parses(c, rustfmt)[0] for c in candidates):
            bad.append(f"{ent['python']} [{','.join(ent['types'])}]: {ent['rust']}")
    for ent in entries:
        if ent["kind"] == "type" and ent["rust"] and not ent["rust"].startswith("$"):
            ok, _ = rustfmt_parses(f"fn f(_x: {_sub(ent['rust'])}) {{}}", rustfmt)
            if not ok:
                bad.append(f"type {ent['python']}: {ent['rust']}")
    return bad


def check_notice(src: Path, out: Path) -> str | None:
    notice = out / "NOTICE"
    lic = src / "LICENSE"
    if not lic.exists():
        return "py2many LICENSE not found in the source dir"
    if not notice.exists():
        return "NOTICE is missing"
    norm = lambda s: re.sub(r"\s+", " ", s).strip()  # noqa: E731
    if norm(lic.read_text()) not in norm(notice.read_text()):
        return "NOTICE does not contain py2many's LICENSE text verbatim; update NOTICE"
    return None


# ---------------------------------------------------------------------------
# 5. Test cases and manifest
# ---------------------------------------------------------------------------

BLOCKERS_DOC = {
    "class": "class definitions are out of P0/P1 scope",
    "async": "async def / await / async for / async with",
    "try": "try/except/finally",
    "with": "context managers",
    "yield": "generators",
    "global": "global statement",
    "nonlocal": "nonlocal statement",
    "match": "structural pattern matching",
    "walrus": "assignment expressions",
    "starred": "starred expressions / unpacking",
    "delete": "del statement",
    "raise": "raise statement",
    "decorator": "decorated functions",
    "py2many-dialect": "imports py2many/ctypes/adt/pytest helpers that are not plain Python",
    "non-core-import": "imports a module outside typing/__future__/math/sys (stdlib mapping not in P0/P1)",
}
CORE_MODULES = {"typing", "__future__", "math", "sys"}
DIALECT_MODULES = {"py2many", "ctypes", "adt", "argparse_dataclass", "pytest"}

RUST_MARKERS = ["unsupported", "raise!(", "starred!(", "try {", "todo!", "unimplemented"]


def constructs(tree: ast.Module) -> tuple[dict, list[str]]:
    found: set[str] = set()
    imports: set[str] = set()
    counts = {"functions": 0}
    for node in ast.walk(tree):
        n: Any = node  # the `type(n) is ...` dispatch below narrows by hand
        t = type(node)
        if t in (ast.AsyncFunctionDef, ast.Await, ast.AsyncFor, ast.AsyncWith):
            found.add("async")
        if t is ast.FunctionDef or t is ast.AsyncFunctionDef:
            counts["functions"] += 1
            if n.decorator_list:
                found.add("decorator")
            a = n.args
            if a.vararg:
                found.add("varargs")
            if a.kwarg:
                found.add("kwargs")
            if a.defaults or a.kw_defaults:
                found.add("default_args")
            if n.returns or any(x.annotation for x in a.args):
                found.add("annotated")
        elif t is ast.ClassDef:
            found.add("class")
            if n.decorator_list:
                found.add("decorator")
        elif t in (ast.Try, getattr(ast, "TryStar", ast.Try)):
            found.add("try")
        elif t is ast.Lambda:
            found.add("lambda")
        elif t is ast.NamedExpr:
            found.add("walrus")
        elif t is ast.Match:
            found.add("match")
        elif t is ast.Global:
            found.add("global")
        elif t is ast.Nonlocal:
            found.add("nonlocal")
        elif t in (ast.Yield, ast.YieldFrom):
            found.add("yield")
        elif t is ast.With:
            found.add("with")
        elif t is ast.Raise:
            found.add("raise")
        elif t is ast.Assert:
            found.add("assert")
        elif t is ast.Delete:
            found.add("delete")
        elif t is ast.Starred:
            found.add("starred")
        elif t is ast.JoinedStr:
            found.add("fstring")
        elif t is ast.IfExp:
            found.add("ifexp")
        elif t in (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp):
            found.add("comprehension")
            found.add(
                {
                    ast.ListComp: "listcomp",
                    ast.SetComp: "setcomp",
                    ast.DictComp: "dictcomp",
                    ast.GeneratorExp: "genexp",
                }[t]
            )
        elif t is ast.Slice:
            found.add("slice")
        elif t is ast.For:
            found.add("for")
            if n.orelse:
                found.add("loop_else")
        elif t is ast.While:
            found.add("while")
            if n.orelse:
                found.add("loop_else")
        elif t is ast.AugAssign:
            found.add("augassign")
        elif t is ast.Compare and len(n.ops) > 1:
            found.add("chained_compare")
        elif t is ast.Assign and any(isinstance(x, ast.Tuple) for x in n.targets):
            found.add("tuple_unpack")
        elif t is ast.Import:
            imports.update(a.name.split(".")[0] for a in n.names)
        elif t is ast.ImportFrom:
            imports.add((n.module or ".").split(".")[0])
        elif t is ast.Constant and isinstance(n.value, bytes):
            found.add("bytes_literal")
        elif t is ast.Constant and isinstance(n.value, complex):
            found.add("complex_literal")
    if imports & DIALECT_MODULES:
        found.add("py2many-dialect")
    elif imports - CORE_MODULES:
        found.add("non-core-import")
    has_main_guard = any(
        isinstance(n, ast.If)
        and isinstance(n.test, ast.Compare)
        and isinstance(n.test.left, ast.Name)
        and n.test.left.id == "__name__"
        for n in tree.body
    )
    if has_main_guard:
        found.add("main_guard")
    counts["classes"] = sum(isinstance(n, ast.ClassDef) for n in ast.walk(tree))
    return {"constructs": sorted(found), "imports": sorted(imports), "counts": counts}, sorted(
        found
    )


def mine_cases(src: Path, out: Path, rustfmt: str | None) -> dict:
    cases_src = src / "tests" / "cases"
    expected_src = src / "tests" / "expected"
    dest = out / "tests" / "data" / "py2many_cases"
    dest.mkdir(parents=True, exist_ok=True)
    for old in list(dest.glob("*.py")) + list(dest.glob("*.py2many.rs")):
        old.unlink()
    manifest_cases = []
    # Excluded on purpose: provenance unclear (name suggests an Apache-2.0 Google Wuffs example, no header).
    skip = {"hello-wuffs"}
    for py in sorted(p for p in cases_src.glob("*.py") if p.stem not in skip):
        name = py.stem
        text = py.read_text(encoding="utf-8")
        shutil.copyfile(py, dest / py.name)
        entry: dict = {
            "name": name,
            "file": py.name,
            "sha256": hashlib.sha256(py.read_bytes()).hexdigest(),
            "lines": text.count("\n") + 1,
            "py2many_path": f"tests/cases/{py.name}",
        }
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            entry.update(
                parse_ok=False,
                parse_error=str(exc)[:120],
                constructs=[],
                imports=[],
                counts={},
                blockers=["unparseable"],
                plain_p0_p1=False,
            )
        else:
            info, found = constructs(tree)
            blockers = [b for b in BLOCKERS_DOC if b in found]
            entry.update(parse_ok=True, plain_p0_p1=not blockers, blockers=blockers, **info)
        rs = expected_src / f"{name}.rs"
        if rs.exists():
            ref = dest / f"{name}.py2many.rs"
            shutil.copyfile(rs, ref)
            code = rs.read_text(encoding="utf-8")
            entry["expected_rust"] = ref.name
            entry["py2many_expected_path"] = f"tests/expected/{name}.rs"
            entry["reference_markers"] = [m for m in RUST_MARKERS if m in code]
            if rustfmt:
                ok, err = rustfmt_parses(code, rustfmt)
                entry["reference_parses"] = ok
                if not ok:
                    entry["reference_parse_error"] = err
            else:
                entry["reference_parses"] = None
        else:
            entry["expected_rust"] = None
            entry["reference_parses"] = None
        manifest_cases.append(entry)
    rf_ver = None
    if rustfmt:
        rf_ver = subprocess.run(
            [rustfmt, "--version"], capture_output=True, text=True
        ).stdout.strip()
    refs = [c for c in manifest_cases if c["expected_rust"]]
    manifest = {
        "about": (
            "Input Python and REFERENCE-ONLY Rust copied from py2many (MIT, see NOTICE). "
            "The .py2many.rs files are what py2many produced; they are not verified "
            "translations and several contain placeholder text. `reference_parses` "
            "only says rustfmt can parse the file."
        ),
        "source_project": "py2many",
        "source_version": None,  # filled by caller
        "blocker_policy": BLOCKERS_DOC,
        "plain_p0_p1_rule": "no blocker construct present",
        "parse_checker": f"{rf_ver} --edition 2021 --emit stdout (stdin)" if rf_ver else None,
        "totals": {
            "cases": len(manifest_cases),
            "plain_p0_p1": sum(c["plain_p0_p1"] for c in manifest_cases),
            "references": len(refs),
            "references_parse": sum(1 for c in refs if c["reference_parses"]),
            "references_with_markers": sum(1 for c in refs if c["reference_markers"]),
        },
        "cases": manifest_cases,
    }
    return manifest


# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("src", type=Path, help="unpacked py2many source directory")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT, help="python2rust repo root")
    ap.add_argument("--no-rustfmt", action="store_true", help="skip rustfmt checks")
    args = ap.parse_args(argv)
    src, out = args.src.resolve(), args.out.resolve()
    if not (src / "pyrs" / "plugins.py").exists():
        print(f"{src} does not look like a py2many source tree", file=sys.stderr)
        return 2
    rustfmt = None if args.no_rustfmt else shutil.which("rustfmt")
    if rustfmt is None and not args.no_rustfmt:
        print("warning: rustfmt not found; template and reference checks skipped", file=sys.stderr)

    facts = extract(src)
    entries, warnings = build_entries(facts)
    toml_path = out / "src" / "python2rust" / "data" / "py2many_builtins.toml"
    write_toml(toml_path, entries, facts)
    tomllib.loads(toml_path.read_text(encoding="utf-8"))  # must parse

    status = {}
    for ent in entries:
        status[ent["status"]] = status.get(ent["status"], 0) + 1

    problems: list[str] = []
    if rustfmt:
        problems += [f"template does not parse: {b}" for b in check_templates(entries, rustfmt)]
    notice_problem = check_notice(src, out)
    if notice_problem:
        problems.append(notice_problem)

    manifest = mine_cases(src, out, rustfmt)
    manifest["source_version"] = facts["version"]
    (out / "tests" / "data" / "py2many_cases" / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    print(f"py2many {facts['version']}: {len(entries)} builtin entries -> {toml_path}")
    print("  status: " + ", ".join(f"{k}={v}" for k, v in sorted(status.items())))
    print(f"  helpers: {len({e_['helper'] for e_ in entries if e_['helper']})}")
    t = manifest["totals"]
    print(
        f"  cases: {t['cases']} (plain P0/P1: {t['plain_p0_p1']}), references: "
        f"{t['references']} ({t['references_parse']} parse, "
        f"{t['references_with_markers']} contain placeholder markers)"
    )
    for w in warnings:
        print(f"  warning: {w}")
    for p in problems:
        print(f"  PROBLEM: {p}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
