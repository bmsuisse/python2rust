"""Typed Rust IR with Python spans. Rust text is produced only by `emit`.

Expressions carry their Rust type (`ty`) so passes (ownership, source maps) never parse text.
"""

from __future__ import annotations

import ast
import copy
import dataclasses
from collections.abc import Iterator
from dataclasses import dataclass, field

from .rtypes import UNIT, UNKNOWN, RType


@dataclass(frozen=True)
class Span:
    file: str
    line: int
    col: int
    end_line: int
    end_col: int


def span_of(node: ast.AST | None, file: str) -> Span | None:
    line = getattr(node, "lineno", None)
    if node is None or not isinstance(line, int):
        return None
    col = getattr(node, "col_offset", 0)
    return Span(
        file,
        line,
        col,
        getattr(node, "end_lineno", line) or line,
        getattr(node, "end_col_offset", 0) or 0,
    )


@dataclass(kw_only=True)
class Node:
    span: Span | None = None


# -- patterns ---------------------------------------------------------------------------
@dataclass
class PVar(Node):
    name: str
    mut: bool = False


@dataclass
class PTuple(Node):
    elems: list[Pat]


@dataclass
class PWild(Node):
    pass


@dataclass
class PExpr(Node):
    """A literal or path pattern (`3`, `"a"`, `Color::Red`)."""

    expr: RExpr


@dataclass
class POr(Node):
    alts: list[Pat]


@dataclass
class PBind(Node):
    name: str
    pat: Pat


Pat = PVar | PTuple | PWild | PExpr | POr | PBind


# -- expressions ------------------------------------------------------------------------
@dataclass(kw_only=True)
class Expr(Node):
    ty: RType = UNKNOWN


LitValue = int | float | bool | str | bytes | None


@dataclass(kw_only=True)
class Lit(Expr):
    kind: str  # int float bool str none unit bytes
    value: LitValue = None
    suffixed: bool = (
        False  # print `1_i64` (arguments to closures whose parameter types are inferred)
    )


@dataclass(kw_only=True)
class Var(Expr):
    name: str


@dataclass(kw_only=True)
class Path(Expr):
    path: str
    borrowed: bool = False  # a const/static item: moving it out needs a conversion


@dataclass(kw_only=True)
class Attr(Expr):
    base: RExpr
    name: str


@dataclass(kw_only=True)
class Index(Expr):
    base: RExpr
    index: RExpr


@dataclass(kw_only=True)
class Call(Expr):
    func: RExpr
    args: list[RExpr] = field(default_factory=list)


@dataclass(kw_only=True)
class Method(Expr):
    recv: RExpr
    name: str
    args: list[RExpr] = field(default_factory=list)
    turbofish: RType | None = None
    mut_recv: bool = False


@dataclass(kw_only=True)
class Macro(Expr):
    """format/println/vec/vec_repeat/assert/matches/json."""

    name: str
    args: list[RExpr] = field(default_factory=list)
    template: str | None = None
    pat: Pat | None = None


@dataclass(kw_only=True)
class Un(Expr):
    op: str
    operand: RExpr


@dataclass(kw_only=True)
class Bin(Expr):
    op: str
    left: RExpr
    right: RExpr


@dataclass(kw_only=True)
class Cast(Expr):
    operand: RExpr


@dataclass(kw_only=True)
class Ref(Expr):
    operand: RExpr
    mut: bool = False
    elide: bool = (
        False  # the operand is already a `&T` in Rust (literals, const items): print it as-is
    )


@dataclass(kw_only=True)
class Deref(Expr):
    operand: RExpr


@dataclass(kw_only=True)
class Borrow(Expr):
    """`handle.borrow()` / `handle.borrow_mut()`: the VALUE a `Shared<T>` handle holds (ty: T)."""

    operand: RExpr
    mut: bool = False  # decided by the ownership pass from how the value is used
    deref: bool = False  # `*handle.borrow()`: operands of operators


@dataclass(kw_only=True)
class Closure(Expr):
    params: list[Pat] = field(default_factory=list)
    body: RExpr
    move: bool = False  # the closure outlives the statement that makes it


@dataclass(kw_only=True)
class IfX(Expr):
    cond: RExpr
    then: RExpr
    other: RExpr


@dataclass(kw_only=True)
class BlockX(Expr):
    stmts: list[RStmt] = field(default_factory=list)
    tail: RExpr | None = None
    label: str | None = None  # `'try1: { .. }`: `break 'try1 value` leaves the block (try lowering)


@dataclass(kw_only=True)
class TupleX(Expr):
    elems: list[RExpr] = field(default_factory=list)


@dataclass(kw_only=True)
class ArrayX(Expr):
    elems: list[RExpr] = field(default_factory=list)


@dataclass(kw_only=True)
class StructLit(Expr):
    name: str
    fields: list[tuple[str, RExpr]] = field(default_factory=list)
    base: RExpr | None = None  # `..base` struct update


@dataclass(kw_only=True)
class RangeX(Expr):
    lo: RExpr
    hi: RExpr
    inclusive: bool = False


@dataclass(kw_only=True)
class Template(Expr):
    """User-supplied Rust (library_map entries); `{0}`, `{1}` are replaced by the lowered args."""

    template: str
    args: list[RExpr] = field(default_factory=list)


@dataclass(kw_only=True)
class Question(Expr):
    """Propagate an error: `operand?`, or, with a label, `match operand { Ok(v) => v, Err(e) => break 'label Err(e) }`."""

    operand: RExpr
    label: str | None = None


@dataclass(kw_only=True)
class CloneX(Expr):
    operand: RExpr


@dataclass(kw_only=True)
class TodoX(Expr):
    marker: str


# -- statements -------------------------------------------------------------------------
@dataclass
class Let(Node):
    pat: Pat
    ty: RType | None = None
    init: RExpr | None = None


@dataclass
class Assign(Node):
    lhs: RExpr
    rhs: RExpr
    op: str = "="


@dataclass
class ExprS(Node):
    expr: RExpr


@dataclass
class Return(Node):
    value: RExpr | None = None
    tail: bool = False


@dataclass
class Break(Node):
    label: str | None = None
    value: RExpr | None = None


@dataclass
class Continue(Node):
    pass


@dataclass
class IfS(Node):
    cond: RExpr
    then: list[RStmt]
    other: list[RStmt] | None = None
    binding: Pat | None = None


@dataclass
class WhileS(Node):
    cond: RExpr
    body: list[RStmt]


@dataclass
class LoopS(Node):
    body: list[RStmt]


@dataclass
class ForS(Node):
    pat: Pat
    iter: RExpr
    body: list[RStmt]


@dataclass
class Arm(Node):
    pat: Pat
    body: list[RStmt]
    guard: RExpr | None = None


@dataclass
class MatchS(Node):
    subject: RExpr
    arms: list[Arm]


@dataclass
class TodoS(Node):
    marker: str


@dataclass
class CommentS(Node):
    text: str


# -- items ------------------------------------------------------------------------------
@dataclass(frozen=True)
class Ident:
    """A path/identifier value inside an attribute (`Query`, `Binary`, `Object`)."""

    name: str


# str is a quoted string literal; a tuple is a nested list: `rename(serialize = "a")`
AttrValue = str | int | float | bool | RType | Ident | tuple
Arg = tuple[str, AttrValue | None]  # (key, value) or (flag, None)


@dataclass
class Attribute:
    """`#[name(key = value, flag, ...)]`: structured, rendered only by the emitter."""

    name: str
    args: list[Arg] = field(default_factory=list)


@dataclass
class FieldDef(Node):
    name: str
    ty: RType
    doc: list[str] = field(default_factory=list)
    attrs: list[Attribute] = field(default_factory=list)


@dataclass
class Struct(Node):
    name: str
    fields: list[FieldDef]
    derives: list[str]
    doc: list[str] = field(default_factory=list)
    attrs: list[Attribute] = field(default_factory=list)
    vis: str = "pub "
    tuple_inner: RType | None = None  # NewType: `struct X(pub T);`


@dataclass
class Variant(Node):
    name: str
    doc: list[str] = field(default_factory=list)
    attrs: list[Attribute] = field(default_factory=list)
    payload: RType | None = None
    discriminant: str | None = None


@dataclass
class EnumDef(Node):
    name: str
    variants: list[Variant]
    derives: list[str]
    doc: list[str] = field(default_factory=list)
    attrs: list[Attribute] = field(default_factory=list)
    vis: str = "pub "


@dataclass
class Param:
    name: str
    ty: RType
    mut: bool = False


@dataclass
class OperationParam:
    name: str
    ty: RType
    location: str = "query"  # path | query | header | cookie
    required: bool = True
    description: str | None = None


@dataclass
class Response:
    status: int
    description: str = ""
    body: RType | None = None


@dataclass
class Operation:
    """An HTTP operation (`#[utoipa::path]`). The 0.2 route frontend fills it; 0.1 only renders it."""

    method: str
    path: str
    operation_id: str | None = None
    tag: str | None = None
    params: list[OperationParam] = field(default_factory=list)
    request_body: RType | None = None
    responses: list[Response] = field(default_factory=list)
    security: list[str] = field(default_factory=list)


@dataclass
class Function(Node):
    name: str
    params: list[Param]
    ret: RType = UNIT
    body: list[RStmt] = field(default_factory=list)
    doc: list[str] = field(default_factory=list)
    vis: str = "pub "
    is_async: bool = False
    operation: Operation | None = None
    decorators: list[Decorator] = field(default_factory=list)
    attrs: list[Attribute] = field(default_factory=list)  # e.g. `#[test]`
    abstract: bool = False  # trait method declaration ending in `;` with no body


@dataclass
class Const(Node):
    name: str
    ty: RType
    value: RExpr
    kind: str = "const"  # "const" or "static" (LazyLock)
    vis: str = "pub "
    doc: list[str] = field(default_factory=list)


@dataclass
class TypeAlias(Node):
    name: str
    target: RType
    vis: str = "pub "


# -- 0.2 nodes: part of the IR now, lowered later ---------------------------------------
# ADR: exceptions. One crate-level error type, `PyError { kind: ExcKind, message, source }`, where
# `ExcKind` is GENERATED from the exception classes of the translated code: one variant per class
# (builtin ValueError/KeyError/... plus user subclasses) and `fn parent(self) -> Option<ExcKind>` /
# `fn is_a(self, ancestor: ExcKind) -> bool` generated from the class graph. Functions that can
# raise return `Result<T, PyError>`; `raise X(m)` is `return Err(PyError::new(ExcKind::X, m))`,
# calls to fallible functions use `?`, and `except A, B as e:` is a guard on `e.kind.is_a(A)`, so
# catching a base class catches subclasses exactly like Python. No per-module error enums. Raise
# sets are inferred by a pass over the IR (callee fixpoint), never by lowering. Until then the
# nodes below render as explicit `todo!()` with the stable codes PY2RS011/012/013/014/024/025/027.


@dataclass(kw_only=True)
class AwaitX(Expr):
    operand: RExpr


@dataclass(kw_only=True)
class YieldX(Expr):
    """`yield` / generator expression body (0.2: eager Vec or a stream, by use)."""

    operand: RExpr | None = None


@dataclass
class Handler(Node):
    kinds: list[str]  # exception class names; empty = bare `except`
    name: str | None
    body: list[RStmt]


@dataclass
class TryS(Node):
    body: list[RStmt]
    handlers: list[Handler]
    orelse: list[RStmt] = field(default_factory=list)
    finalbody: list[RStmt] = field(default_factory=list)


@dataclass
class RaiseS(Node):
    kind: str | None  # None = bare `raise` (re-raise)
    args: list[RExpr] = field(default_factory=list)
    cause: RExpr | None = None


@dataclass
class WithS(Node):
    items: list[tuple[RExpr, Pat | None]]
    body: list[RStmt]
    is_async: bool = False


@dataclass
class Decorator:
    name: str
    args: list[RExpr] = field(default_factory=list)


@dataclass
class ImplBlock(Node):
    """`impl Target { ... }` or `impl Trait for Target { ... }` containing constants and methods."""

    target: str
    methods: list[Function] = field(default_factory=list)
    trait: str | None = None
    consts: list[Const] = field(default_factory=list)


@dataclass
class TraitDef(Node):
    """`pub trait Name { ... }` lowered from Python `Protocol` or `ABC`."""

    name: str
    methods: list[Function] = field(default_factory=list)
    doc: list[str] = field(default_factory=list)
    vis: str = "pub "


@dataclass
class ClassDef(Node):
    """A plain class: fields, methods and bases (0.2: struct + impl, traits for protocols)."""

    name: str
    bases: list[str] = field(default_factory=list)
    fields: list[FieldDef] = field(default_factory=list)
    methods: list[Function] = field(default_factory=list)
    decorators: list[Decorator] = field(default_factory=list)


@dataclass
class ModItem(Node):
    """An inline module (`#[cfg(test)] mod tests { use super::*; ... }`)."""

    name: str
    items: list[Item]
    attrs: list[Attribute] = field(default_factory=list)
    uses: list[str] = field(default_factory=list)


@dataclass
class Validator(Node):
    """A generated `deserialize_with` function applying Pydantic's rules (rt::pydantic)."""

    name: str
    ty: RType
    rules: list[tuple[str, int | float | str | None]] = field(default_factory=list)


@dataclass
class WireImpl(Node):
    """`impl From<rt::pydantic::Object<Wire>> for Target`: moves the fields of the private wire struct
    (which derives Deserialize) into the public model, so the model itself rejects non-objects."""

    target: str
    wire: str
    fields: list[str]


@dataclass
class TodoItem(Node):
    """A TODO in item position (Rust has no todo!() there): rendered as a line comment."""

    marker: str


@dataclass
class CommentItem(Node):
    lines: list[str]


Item = (
    Struct
    | EnumDef
    | Function
    | Const
    | TypeAlias
    | TodoItem
    | CommentItem
    | ClassDef
    | ImplBlock
    | TraitDef
    | ModItem
    | Validator
    | WireImpl
)


@dataclass
class Module:
    doc: list[str] = field(default_factory=list)
    uses: list[str] = field(default_factory=list)
    items: list[Item] = field(default_factory=list)
    vendored_runtime: bool = False


# -- unions over every node (defined last: they name the 0.2 nodes too) --------------
RExpr = (
    Lit | Var | Path | Attr | Index | Call | Method | Macro | Un | Bin | Cast | Ref | Deref | Borrow
    | Closure | IfX | BlockX | TupleX | ArrayX | StructLit | RangeX | CloneX | Template | TodoX
    | AwaitX | YieldX | Question
)  # fmt: skip

RStmt = (
    Let
    | Assign
    | ExprS
    | Return
    | Break
    | Continue
    | IfS
    | WhileS
    | LoopS
    | ForS
    | MatchS
    | TodoS
    | CommentS
    | TryS
    | RaiseS
    | WithS
)


# -- small builders ---------------------------------------------------------------------
def lit(kind: str, value: LitValue, ty: RType, span: Span | None = None) -> Lit:
    return Lit(kind=kind, value=value, ty=ty, span=span)


def method(
    recv: RExpr,
    name: str,
    *args: RExpr,
    ty: RType = UNKNOWN,
    turbofish: RType | None = None,
    mut_recv: bool = False,
) -> Method:
    return Method(
        recv=recv,
        name=name,
        args=list(args),
        turbofish=turbofish,
        mut_recv=mut_recv,
        ty=ty,
        span=recv.span,
    )


def rt(name: str, *args: RExpr, ty: RType = UNKNOWN) -> Call:
    """Call into the python2rust-rt runtime crate (imported as `rt`)."""
    return Call(func=Path(path=f"rt::{name}"), args=list(args), ty=ty)


def walk(node: object) -> Iterator[object]:
    """Every IR node below `node` (and `node` itself), depth first."""
    if isinstance(node, list | tuple):
        for item in node:
            yield from walk(item)
    elif dataclasses.is_dataclass(node) and not isinstance(node, type):
        yield node
        for f in dataclasses.fields(node):
            yield from walk(getattr(node, f.name))


def is_place(e: RExpr) -> bool:
    return isinstance(e, (Var, Attr, Index, Borrow)) or (
        isinstance(e, Deref) and is_place(e.operand)
    )


def dup(e: RExpr) -> RExpr:
    """An independent copy: passes mutate nodes in place, so a node must never appear twice."""
    return copy.deepcopy(e)


def lit_int(e: object) -> int | None:
    """The value of an integer literal, else None."""
    if isinstance(e, Lit) and e.kind == "int" and isinstance(e.value, int):
        return e.value
    return None
