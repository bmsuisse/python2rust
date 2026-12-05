# python2rust data files

## py2many_builtins.toml

A table that maps Python builtins, methods, operators, subscripts, format specs and
types to Rust, mined from [py2many](https://github.com/py2many/py2many) 0.9 (MIT, see
`NOTICE`) and reviewed against Python semantics. It is generated, not hand-edited:

    python3 tools/mine_py2many.py PATH/TO/py2many-X.Y

The script parses py2many's Rust tables with `ast` (it never imports py2many), merges
them with the curated review kept in the script, and writes this file. A py2many key
the review does not claim is written as `status = "unreviewed"`, so mining a newer
py2many shows up as a reviewable diff. It also checks that every Rust template parses
(rustfmt) and that `NOTICE` still holds py2many's license text.

### Entry schema

    [[builtin]]
    python        = "str.split"          # name; methods are "type.method", operators are the symbol
    kind          = "method"             # function | method | operator | constant | type | format
                                         # | subscript | subscript-assign | slice | statement | syntax | attribute
    types         = ["str"]              # argument/receiver types this overload applies to (optional)
    arity         = "0"                  # "1", "2", "3+", "1+key", "2 (range-proven)" ... free text (optional)
    rust          = "$self.split_whitespace().collect::<Vec<&str>>()"
    status        = "direct"             # see below
    helper        = ""                   # runtime helper name, required when status = needs-runtime-helper
    imports       = ["std::collections::HashSet"]   # `use` paths the template needs (optional)
    crates        = ["indexmap"]         # crates the template needs (optional)
    min_rust      = "1.77"               # minimum Rust version, if relevant (optional)
    origin        = "py2many"            # py2many = a py2many table has this key; original = it does not
    source        = "pyrs/transpiler.py:_STR_METHODS + _visit_str_method['split']"
    py2many_emits = "..."                # what py2many emits, for comparison (optional)
    notes         = "..."                # caveats; "ERROR-GAP:" marks Python-raises vs Rust-returns-nan/inf

The same `python` name appears several times when the Rust differs by argument type or
arity. Select by `(python, types, arity)`.

Placeholders in `rust`: `$0`..`$9` positional arguments, `$self` the receiver, `$args`
all arguments comma-joined, `$T` the element type, any other `$name` a keyword argument
or a generated name. `$` avoids a clash with Rust format-string braces.

### Status values

| status | meaning |
|---|---|
| `direct` | faithful for the stated types; any remaining edge cases are in `notes` |
| `corrected` | py2many has a mapping, but it is wrong or lossy; `rust` is the replacement and `py2many_emits` shows the original |
| `needs-runtime-helper` | no faithful inline Rust exists (floor division, `%`, `round`, `str` length, slicing, float `str`, ...). `rust` calls `p2r::<helper>`; the helper is described in a `[[helper]]` table |
| `compile-time` | resolved while transpiling (for example `isinstance` on a statically known type) |
| `unsupported` | reject loudly; py2many's output is not usable |
| `unreviewed` | present in the mined py2many version, not yet reviewed |

### Policies baked into the table

- Python `int` maps to `i64` (py2many uses `i32`, which silently truncates). Arithmetic that
  can overflow is `needs-runtime-helper` (checked), with a plain-operator variant marked
  `range-proven` for use when range analysis shows no overflow.
- `dict` maps to `indexmap::IndexMap` (insertion order, as Python), not `HashMap`.
- `p2r` is a placeholder name for a runtime helper crate. No such crate exists yet; the
  `[[helper]]` entries are its proposed signatures and semantics.
- Every template is syntax-checked by the mining script (rustfmt). Templates that do not
  use `p2r::` helpers were additionally compiled by hand against sample values (rustc
  1.100) for the common cases, but there is no compile gate in the script yet: helpers
  and generic types referenced by the others do not exist. Claims marked "verified" in
  `notes` were checked with rustc 1.100 and CPython 3.15 while mining.
- Entries with `origin = "original"` are our own recommendation, not derived from py2many.

### Other tables in the file

- `[keywords]`: Rust reserved words, the subset that can collide with Python identifiers,
  the ones py2many escapes, and the ones it misses (`let`, `mod`, `self`, `static`,
  `crate`, ...). `crate`, `self`, `Self`, `super` cannot use `r#` raw identifiers.
- `[width_rank]`: py2many's numeric widening order. Reference only.
- `[status_values]`, `[meta]`: legend and mining metadata.

## Test inputs

`tests/data/py2many_cases/` holds py2many's own test programs and its expected Rust,
with a `manifest.json` describing each (constructs used, whether it fits P0/P1, whether
the reference Rust parses). See `docs/FROM_PY2MANY.md`.
