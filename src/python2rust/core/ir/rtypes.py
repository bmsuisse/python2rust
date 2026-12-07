"""Rust types. `RType.name` is the Rust spelling; `tuple`, `Iter`, `Fn`, `&`, `&mut` and `?` are internal."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RType:
    name: str
    args: tuple[RType, ...] = ()

    def rust(self) -> str:
        if self.name == "?":
            return "_"
        if self.name == "&":
            return f"&{self.args[0].rust()}"
        if self.name == "&mut":
            return f"&mut {self.args[0].rust()}"
        if self.name == "[]":
            return f"[{self.args[0].rust()}]"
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
NOT_CLONED = frozenset(
    {
        "Iter",
        "Fn",
        "?",
        "duckdb::Connection",
        "rusqlite::Connection",
        "postgres::Client",
        "sqlx::PgConnection",
        "sqlx::pool::PoolConnection<sqlx::Postgres>",
        "sqlx::Transaction<'_, sqlx::Postgres>",
        "tokio::task::JoinHandle",
    }
)  # moved or borrowed as-is, never cloned
MAP, SET = "IndexMap", "IndexSet"


def option(inner: RType) -> RType:
    return inner if inner.name == "Option" else T("Option", inner)


SHARED = "rt::Shared"  # a user class called Shared must not collide: the name carries the path


def trait_name_of(ty: RType) -> str | None:
    """If `ty` is `Rc<dyn Trait>` / `Arc<dyn Trait>` / `Box<dyn Trait>`, return `Trait`."""
    t = peel(ty)
    if (
        t.name in ("std::rc::Rc", "std::sync::Arc", "Box")
        and len(t.args) == 1
        and t.args[0].name.startswith("dyn ")
    ):
        return t.args[0].name[4:]
    return None


def peel(ty: RType) -> RType:
    """The value type: references and Shared handles are looked through."""
    while ty.name in ("&", "&mut", SHARED):
        ty = ty.args[0]
    return ty


def is_ref(ty: RType) -> bool:
    return ty.name in ("&", "&mut")


def is_copy(ty: RType) -> bool:
    return (
        ty.name in COPY_NAMES
        or (ty.name == "Option" and len(ty.args) == 1 and is_copy(ty.args[0]))
        or (ty.name == "tuple" and all(is_copy(a) for a in ty.args))
    )


def arg(ty: RType, i: int = 0) -> RType:
    ty = peel(ty)
    return ty.args[i] if len(ty.args) > i else UNKNOWN


def elem_type(ty: RType) -> RType:
    ty = peel(ty)
    if ty.name == "String":
        return STR
    return arg(ty) if ty.name in ("Vec", SET, "Iter", MAP) else UNKNOWN


def _unshare(ty: RType) -> RType:
    while ty.name == SHARED:
        ty = ty.args[0]
    return ty


def compatible(a: RType, b: RType) -> bool:
    """Can a variable of type `a` be assigned a value of type `b` (after None/int->float coercion)?"""
    a, b = _unshare(a), _unshare(b)
    if a.unknown or b.unknown or a == b:
        return True
    if {a.name, b.name} <= {"i64", "f64"}:
        return True
    if a.name == "Option" and b.name != "Option":
        return compatible(arg(a), b)
    if a.name != b.name or len(a.args) != len(b.args):
        return False
    return all(compatible(x, y) for x, y in zip(a.args, b.args, strict=False))


def unify(a: RType, b: RType) -> RType:
    """Common type of two branches (None and T unify to Option<T>)."""
    a, b = _unshare(a), _unshare(b)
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
