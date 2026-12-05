"""The type model behind `verify --level equiv`.

Two small models, both parsed from text, never from running the user's code:

* `Ty`: a JSON-able shape parsed from a Python annotation (`int`, `list[str]`, `dict[str, int]`,
  `tuple[int, str]`, `Optional[float]`, ...). It drives input generation, shrinking and comparison.
* `RTy`: a Rust type parsed from the generated signature (`i64`, `&str`, `Vec<f64>`,
  `IndexMap<String, V>`, `Result<T, E>`, ...). It drives the generated Rust harness.

Anything outside these models raises `Unsupported(reason)`; the caller reports the function as
`equiv: not-applicable` with that reason. Standard library only (Hypothesis is optional).
"""

from __future__ import annotations

import ast
import math
import random
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

# A Ty is a nested tuple whose first item is the kind:
#   ("int",) ("float",) ("str",) ("bool",) ("none",) ("any",)
#   ("list", T) ("tuple", (T, ...)) ("tuplev", T) ("dict", V) ("opt", T) ("model", name)
# dict keys are always str (JSON objects). The same tuples travel as JSON lists to the runner.
Ty = tuple[Any, ...]

I64_MIN, I64_MAX = -(2**63), 2**63 - 1


class Unsupported(Exception):
    """The signature is outside what equivalence testing can handle (the message is the reason)."""


# --- Python annotations -------------------------------------------------------------------------

_SIMPLE: dict[str, Ty] = {
    "int": ("int",),
    "float": ("float",),
    "str": ("str",),
    "bool": ("bool",),
    "None": ("none",),
}
_LISTS = {"list", "List", "Sequence", "MutableSequence"}
_DICTS = {"dict", "Dict", "Mapping", "MutableMapping"}
_TUPLES = {"tuple", "Tuple"}


def _base_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _union(members: list[Ty], text: str) -> Ty:
    rest = [m for m in members if m != ("none",)]
    if len(rest) == 1 and len(members) == 2:
        return ("opt", rest[0])
    raise Unsupported(f"union type {text} (only Optional[T] is supported)")


def parse_ann(node: ast.expr | None, models: frozenset[str] | set[str] = frozenset()) -> Ty:
    """Python annotation AST -> Ty, or `Unsupported`."""
    if node is None:
        raise Unsupported("missing type annotation")
    text = ast.unparse(node)
    if isinstance(node, ast.Constant):
        if node.value is None:
            return ("none",)
        if isinstance(node.value, str):
            try:
                return parse_ann(ast.parse(node.value, mode="eval").body, models)
            except SyntaxError:
                raise Unsupported(f"annotation {text} is not parseable") from None
    if isinstance(node, ast.Name | ast.Attribute):
        name = _base_name(node)
        if isinstance(node, ast.Name) and name in _SIMPLE:
            return _SIMPLE[name]
        if name in models:
            return ("model", name)
        raise Unsupported(f"type {text} is not JSON-comparable")
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        parts: list[ast.expr] = []

        def flat(n: ast.expr) -> None:
            if isinstance(n, ast.BinOp) and isinstance(n.op, ast.BitOr):
                flat(n.left)
                flat(n.right)
            else:
                parts.append(n)

        flat(node)
        return _union([parse_ann(p, models) for p in parts], text)
    if isinstance(node, ast.Subscript):
        base = _base_name(node.value)
        sl = node.slice
        args = list(sl.elts) if isinstance(sl, ast.Tuple) else [sl]
        if base in _LISTS and len(args) == 1:
            return ("list", parse_ann(args[0], models))
        if base in _DICTS and len(args) == 2:
            if parse_ann(args[0], models) != ("str",):
                raise Unsupported(f"{text}: only str keys survive a JSON round trip")
            return ("dict", parse_ann(args[1], models))
        if base in _TUPLES:
            if len(args) == 2 and isinstance(args[1], ast.Constant) and args[1].value is ...:
                return ("tuplev", parse_ann(args[0], models))
            return ("tuple", tuple(parse_ann(a, models) for a in args))
        if base == "Optional" and len(args) == 1:
            return ("opt", parse_ann(args[0], models))
        if base == "Union":
            return _union([parse_ann(a, models) for a in args], text)
    raise Unsupported(f"type {text} is not JSON-comparable")


def has_model(ty: Ty) -> bool:
    if ty[0] == "model":
        return True
    if ty[0] in ("list", "tuplev", "dict", "opt"):
        return has_model(ty[1])
    if ty[0] == "tuple":
        return any(has_model(t) for t in ty[1])
    return False


# --- values: fit, wire format ------------------------------------------------------------------


def fits(ty: Ty, v: Any) -> bool:
    """Is the Python value `v` an instance of `ty`? (bool is not an int; int is a float.)"""
    k = ty[0]
    if k == "int":
        return type(v) is int
    if k == "float":
        return type(v) in (int, float)
    if k == "str":
        return isinstance(v, str)
    if k == "bool":
        return isinstance(v, bool)
    if k == "none":
        return v is None
    if k == "any":
        return True
    if k == "opt":
        return v is None or fits(ty[1], v)
    if k == "list":
        return isinstance(v, list) and all(fits(ty[1], x) for x in v)
    if k == "tuplev":
        return isinstance(v, tuple | list) and all(fits(ty[1], x) for x in v)
    if k == "tuple":
        return isinstance(v, tuple | list) and len(v) == len(ty[1]) and all(
            fits(t, x) for t, x in zip(ty[1], v, strict=True)
        )  # fmt: skip
    if k == "dict":
        return isinstance(v, dict) and all(
            isinstance(a, str) and fits(ty[1], b) for a, b in v.items()
        )
    return False


def to_wire(v: Any) -> Any:
    """Python value -> JSON-able (non-finite floats become {"$f": ...}, tuples become lists)."""
    if isinstance(v, float) and not math.isfinite(v):
        return {"$f": "nan" if v != v else ("inf" if v > 0 else "-inf")}
    if isinstance(v, list | tuple):
        return [to_wire(x) for x in v]
    if isinstance(v, dict):
        return {k: to_wire(x) for k, x in v.items()}
    return v


def has_bigint(v: Any) -> bool:
    """Does the value contain an int that does not fit i64 (Rust would overflow or reject it)?"""
    if type(v) is int:
        return not I64_MIN <= v <= I64_MAX
    if isinstance(v, list | tuple):
        return any(has_bigint(x) for x in v)
    if isinstance(v, dict):
        return any(has_bigint(x) for x in v.values())
    return False


# --- input generation ---------------------------------------------------------------------------

EDGE_INTS = [0, 1, -1, 2, -2, 7, 10, 100, -100, 255, 256, 65535, 2**31 - 1, -(2**31), 2**31,
    10**9, 2**40, I64_MAX, I64_MIN]  # fmt: skip
# Past these a Python int no longer fits Rust's i64: they provoke the overflow-drift finding.
BOUNDARY_INTS = [I64_MAX, I64_MIN, I64_MAX + 1, I64_MIN - 1, 2**64, 10**30]
EDGE_FLOATS = [0.0, -0.0, 1.0, -1.0, 0.5, -2.5, 1e-9, 3.14159, 1e9, 1e300, 2.0**53]
SPECIAL_FLOATS = [math.nan, math.inf, -math.inf]
EDGE_STRS = ["", "a", " ", "abc", "Hello, World", "ÄÖÜ äöü ß", "naïve café", "日本語", "😀", "a😀b",
    "line\nbreak", "tab\there", 'quote"s', "x" * 40, "0", "-1"]  # fmt: skip
_ALPHABET = "abcxyz XYZ019_-.,:/é日😀"


def _rand_int(rng: random.Random) -> int:
    return rng.choice(
        [rng.randint(-20, 20), rng.randint(-1000, 1000), rng.randint(-(2**40), 2**40)]
    )


def gen_edges(ty: Ty, *, probe: bool = False) -> list[Any]:
    """Deterministic edge values for a type (the first inputs tried)."""
    k = ty[0]
    if k == "int":
        return [*EDGE_INTS, *(BOUNDARY_INTS if probe else [])]
    if k == "float":
        return [*EDGE_FLOATS, *SPECIAL_FLOATS]
    if k == "str":
        return list(EDGE_STRS)
    if k == "bool":
        return [True, False]
    if k == "none":
        return [None]
    if k == "opt":
        return [None, *gen_edges(ty[1])[:4]]
    if k == "list":
        inner = gen_edges(ty[1])
        return [[], inner[:1], inner[:3], [[]] if ty[1][0] == "list" else inner[:2] * 2]
    if k == "tuplev":
        inner = gen_edges(ty[1])
        return [(), tuple(inner[:1]), tuple(inner[:3])]
    if k == "tuple":
        return [tuple(gen_edges(t)[0] for t in ty[1])]
    if k == "dict":
        inner = gen_edges(ty[1])
        return [{}, {"a": inner[0]}, {"a": inner[0], "b": inner[-1], "": inner[0]}]
    return []


def gen_random(ty: Ty, rng: random.Random, depth: int = 0) -> Any:
    k = ty[0]
    if k == "int":
        return _rand_int(rng)
    if k == "float":
        return rng.choice([rng.uniform(-100, 100), rng.uniform(-1e6, 1e6), float(rng.randint(-9, 9)),
            rng.choice(EDGE_FLOATS)])  # fmt: skip
    if k == "str":
        n = rng.choice([0, 1, 2, 5, 12])
        return "".join(rng.choice(_ALPHABET) for _ in range(n))
    if k == "bool":
        return rng.random() < 0.5
    if k == "none":
        return None
    if k == "opt":
        return None if rng.random() < 0.25 else gen_random(ty[1], rng, depth)
    size = 0 if depth >= 3 else rng.choice([0, 1, 2, 3, 5])
    if k == "list":
        return [gen_random(ty[1], rng, depth + 1) for _ in range(size)]
    if k == "tuplev":
        return tuple(gen_random(ty[1], rng, depth + 1) for _ in range(size))
    if k == "tuple":
        return tuple(gen_random(t, rng, depth + 1) for t in ty[1])
    if k == "dict":
        return {
            gen_random(("str",), rng): gen_random(ty[1], rng, depth + 1)
            for _ in range(min(size, 3))
        }
    raise Unsupported(f"cannot generate values of type {ty[0]}")


def finite_only(ty: Ty, v: Any) -> bool:
    """False if the value holds nan/inf (model payloads must stay plain JSON)."""
    if isinstance(v, float):
        return math.isfinite(v)
    if isinstance(v, list | tuple):
        return all(finite_only(ty, x) for x in v)
    if isinstance(v, dict):
        return all(finite_only(ty, x) for x in v.values())
    return True


# --- shrinking ----------------------------------------------------------------------------------


def shrink_candidates(ty: Ty, v: Any) -> Iterator[Any]:
    """Strictly simpler values than `v`, simplest first (ints toward 0, shorter strings/lists...)."""
    k = ty[0]
    if k == "int":
        step = 1 if v > 0 else -1
        seen: set[int] = set()
        for c in (0, abs(v) if v < 0 else 0, v // 2 if v > 0 else -(-v // 2), v - step):
            if c != v and (abs(c) < abs(v) or c == -v) and c not in seen:
                seen.add(c)
                yield c
    elif k == "float":
        if v != 0.0 or math.copysign(1, v) < 0:
            yield 0.0
        if math.isfinite(v) and v != round(v):
            yield float(round(v))
        if math.isfinite(v) and abs(v) > 1:
            yield v / 2
    elif k == "str":
        if v:
            yield ""
            if len(v) > 1:
                yield v[:1]
                yield v[: len(v) // 2]
                yield v[1:]
                yield v[:-1]
    elif k == "bool":
        if v:
            yield False
    elif k == "opt":
        if v is not None:
            yield None
            yield from shrink_candidates(ty[1], v)
    elif k in ("list", "tuplev"):
        make = list if k == "list" else tuple
        if v:
            yield make()
            for i in range(len(v)):
                yield make([*v[:i], *v[i + 1 :]])
        for i, x in enumerate(v):
            for c in shrink_candidates(ty[1], x):
                yield make([*v[:i], c, *v[i + 1 :]])
    elif k == "tuple":
        for i, (t, x) in enumerate(zip(ty[1], v, strict=True)):
            for c in shrink_candidates(t, x):
                yield (*v[:i], c, *v[i + 1 :])
    elif k == "dict":
        if v:
            yield {}
            for key in v:
                yield {a: b for a, b in v.items() if a != key}
        for key, x in v.items():
            for c in shrink_candidates(ty[1], x):
                yield {**v, key: c}


def shrink(tys: list[Ty], args: list[Any], still_fails: Any, budget: int = 150) -> list[Any]:
    """Greedy shrinker: keep replacing one argument by a simpler value while `still_fails`."""
    cur, steps = list(args), 0
    progress = True
    while progress and steps < budget:
        progress = False
        for i, (ty, v) in enumerate(zip(tys, cur, strict=True)):
            for cand in shrink_candidates(ty, v):
                steps += 1
                trial = [*cur[:i], cand, *cur[i + 1 :]]
                if still_fails(trial):
                    cur, progress = trial, True
                    break
                if steps >= budget:
                    return cur
    return cur


def hypothesis_strategy(ty: Ty) -> Any:
    """A Hypothesis strategy built from our Ty (never from the user's module)."""
    from hypothesis import strategies as st

    k = ty[0]
    if k == "int":
        return st.one_of(
            st.integers(-1000, 1000), st.integers(-(2**40), 2**40), st.sampled_from(EDGE_INTS)
        )
    if k == "float":
        return st.floats()
    if k == "str":
        return st.text(max_size=20)
    if k == "bool":
        return st.booleans()
    if k == "none":
        return st.none()
    if k == "opt":
        return st.none() | hypothesis_strategy(ty[1])
    if k == "list":
        return st.lists(hypothesis_strategy(ty[1]), max_size=5)
    if k == "tuplev":
        return st.lists(hypothesis_strategy(ty[1]), max_size=5).map(tuple)
    if k == "tuple":
        return st.tuples(*(hypothesis_strategy(t) for t in ty[1]))
    if k == "dict":
        return st.dictionaries(st.text(max_size=6), hypothesis_strategy(ty[1]), max_size=3)
    raise Unsupported(f"no strategy for {ty[0]}")


def hypothesis_available() -> bool:
    import importlib.util

    return importlib.util.find_spec("hypothesis") is not None


# --- Rust types ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class RTy:
    kind: str  # int float bool str unit vec map opt tuple result
    args: tuple[RTy, ...] = ()
    owned: str = ""  # Rust type text of an owned value of this type (for `let a0: <owned>`)
    ref: bool = False  # the signature takes/returns it behind `&`
    name: str = (
        ""  # int/float: i64, f64, ...; map: HashMap | BTreeMap | IndexMap; result: error type
    )

    @property
    def has_shared(self) -> bool:
        return "python2rust_rt::Shared<" in self.owned or any(t.has_shared for t in self.args)


_INTS = {"i8", "i16", "i32", "i64", "isize", "u8", "u16", "u32", "u64", "usize"}
_TOKEN = re.compile(r"&|'\w+|\(|\)|\[|\]|<|>|,|::|\w+|\S")


class _RustTypeParser:
    def __init__(self, text: str):
        self.toks = _TOKEN.findall(text)
        self.i = 0
        self.text = text

    def peek(self) -> str:
        return self.toks[self.i] if self.i < len(self.toks) else ""

    def next(self) -> str:
        t = self.peek()
        self.i += 1
        return t

    def expect(self, t: str) -> None:
        if self.next() != t:
            raise Unsupported(f"cannot parse Rust type {self.text!r}")

    def parse(self, *, top: bool) -> RTy:
        t = self.peek()
        if t == "&":
            self.next()
            if self.peek().startswith("'"):
                self.next()
            if self.peek() == "mut":
                raise Unsupported("&mut parameter")
            if not top:
                raise Unsupported("reference nested inside another type")
            inner = self.parse(top=False)
            if inner.kind not in ("str", "vec", "map", "int", "float", "bool", "opt", "tuple"):
                raise Unsupported(f"reference to {self.text}")
            return RTy(inner.kind, inner.args, inner.owned, True, inner.name)
        if t == "(":
            self.next()
            items: list[RTy] = []
            while self.peek() != ")":
                items.append(self.parse(top=False))
                if self.peek() == ",":
                    self.next()
            self.expect(")")
            if not items:
                return RTy("unit", owned="()")
            owned = "(" + ", ".join(i.owned for i in items) + ("," if len(items) == 1 else "") + ")"
            return RTy("tuple", tuple(items), owned)
        if t == "[":
            self.next()
            inner = self.parse(top=False)
            if self.peek() == ";":
                raise Unsupported("fixed-size array")
            self.expect("]")
            return RTy("vec", (inner,), f"Vec<{inner.owned}>", name="slice")
        name = self.next()
        while self.peek() == "::":
            self.next()
            name = self.next()
        if name in _INTS:
            return RTy("int", owned=name, name=name)
        if name in ("f32", "f64"):
            return RTy("float", owned=name, name=name)
        if name == "bool":
            return RTy("bool", owned="bool")
        if name in ("String", "str"):
            return RTy("str", owned="String")
        generics: list[RTy] = []
        raw_generics: list[str] = []
        if self.peek() == "<":
            self.next()
            while self.peek() != ">":
                start = self.i
                if name == "Result" and generics:  # the error type is only named, never mapped
                    depth = 0
                    while self.peek() and (depth or self.peek() not in (",", ">")):
                        depth += {"<": 1, ">": -1}.get(self.next(), 0)
                    raw_generics.append(" ".join(self.toks[start : self.i]))
                    generics.append(RTy("unit"))
                else:
                    generics.append(self.parse(top=False))
                    raw_generics.append(" ".join(self.toks[start : self.i]))
                if self.peek() == ",":
                    self.next()
            self.expect(">")
        if name == "Shared" and len(generics) == 1:
            inner = generics[0]
            return RTy(
                inner.kind, inner.args, f"python2rust_rt::Shared<{inner.owned}>", name=inner.name
            )
        if name == "Vec" and len(generics) == 1:
            return RTy("vec", tuple(generics), f"Vec<{generics[0].owned}>", name="Vec")
        if name in ("HashMap", "BTreeMap", "IndexMap") and len(generics) == 2:
            if generics[0].kind != "str":
                raise Unsupported(f"{name} with non-String keys")
            return RTy("map", (generics[1],), f"{name}<String, {generics[1].owned}>", name=name)
        if name == "Option" and len(generics) == 1:
            return RTy("opt", tuple(generics), f"Option<{generics[0].owned}>")
        if name == "Result" and len(generics) == 2:
            return RTy("result", (generics[0],), name=raw_generics[1])
        if (
            name == "Result" and len(generics) == 1
        ):  # a `type Result<T> = ...` alias: error type unknown
            return RTy("result", (generics[0],), name="?")
        raise Unsupported(f"Rust type {self.text.strip()} has no JSON mapping")


def parse_rust_type(text: str, *, top: bool = True) -> RTy:
    p = _RustTypeParser(text)
    out = p.parse(top=top)
    if p.i < len(p.toks):
        raise Unsupported(f"cannot parse Rust type {text!r}")
    return out


def compat(py: Ty, rs: RTy) -> str | None:
    """None when the Rust type can hold the Python type, else the reason it cannot."""
    k = py[0]
    if k == "int" and rs.kind == "int":
        return None
    if k == "float" and rs.kind == "float":
        return None
    if k in ("bool", "str") and rs.kind == k:
        return None
    if k == "none" and rs.kind == "unit":
        return None
    if k == "opt" and rs.kind == "opt":
        return compat(py[1], rs.args[0])
    if k in ("list", "tuplev") and rs.kind == "vec":
        return compat(py[1], rs.args[0])
    if k == "dict" and rs.kind == "map":
        return compat(py[1], rs.args[0])
    if k == "tuple" and rs.kind == "tuple" and len(py[1]) == len(rs.args):
        for p, r in zip(py[1], rs.args, strict=True):
            if (why := compat(p, r)) is not None:
                return why
        return None
    return f"Python {py[0]} does not match Rust {rs.owned or rs.kind}"
