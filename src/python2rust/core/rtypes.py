"""Rust types and lowered-expression records shared by every lowering module."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RType:
    """A Rust type. `name` is the Rust spelling; `tuple`, `Iter` and `?` are internal."""

    name: str
    args: tuple[RType, ...] = ()

    def rust(self) -> str:
        if self.name == "?":
            return "_"
        if self.name == "tuple":
            inner = ", ".join(a.rust() for a in self.args)
            return f"({inner},)" if len(self.args) == 1 else f"({inner})"
        if self.args:
            return f"{self.name}<{', '.join(a.rust() for a in self.args)}>"
        return self.name

    @property
    def known(self) -> bool:
        return self.name != "?" and all(a.known for a in self.args)

    @property
    def unknown(self) -> bool:
        return self.name == "?"


def T(name: str, *args: RType) -> RType:
    return RType(name, args)


UNKNOWN = T("?")
STR, INT, FLOAT, BOOL, UNIT = T("String"), T("i64"), T("f64"), T("bool"), T("()")
VALUE = T("serde_json::Value")
BYTES = T("Vec", T("u8"))
COPY_NAMES = frozenset({"i64", "f64", "bool", "()", "usize", "u8", "char"})


def option(inner: RType) -> RType:
    return inner if inner.name == "Option" else T("Option", inner)


def is_copy(ty: RType) -> bool:
    return ty.name in COPY_NAMES or (ty.name == "tuple" and all(is_copy(a) for a in ty.args))


def arg(ty: RType, i: int = 0) -> RType:
    return ty.args[i] if len(ty.args) > i else UNKNOWN


def elem_type(ty: RType) -> RType:
    """Element type produced when iterating a value of type `ty`."""
    if ty.name == "String":
        return STR
    if ty.name in ("Vec", "HashSet", "Iter", "HashMap", "Range"):
        return arg(ty)
    return UNKNOWN


def unify(a: RType, b: RType) -> RType:
    """Common type of two branches (None and T unify to Option<T>)."""
    if a.unknown:
        return b
    if b.unknown or a == b:
        return a
    if a.name == "Option" and arg(a).unknown:
        return option(b)
    if b.name == "Option" and arg(b).unknown:
        return option(a)
    if a.name == "Option" and arg(a) == b:
        return a
    if b.name == "Option" and arg(b) == a:
        return b
    if {a.name, b.name} == {"i64", "f64"}:
        return FLOAT
    return a


@dataclass
class RE:
    """A lowered Rust expression with its Python-level type.

    ref: "" for an owned value or a place, "&" for a shared reference, "&mut" for a mutable one.
    place: the expression names existing storage, so moving it out needs a clone.
    """

    code: str
    ty: RType = UNKNOWN
    ref: str = ""
    atom: bool = True
    place: bool = False
    nonneg: bool = False
    lit: tuple[str, object] | None = None  # ("str"|"int"|"float"|"bool"|"none", value)

    def paren(self) -> str:
        return self.code if self.atom else f"({self.code})"
