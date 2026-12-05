"""Typed Rust IR with Python spans. Rust text is produced only by `emit`.

Expressions carry their Rust type (`ty`) so passes (ownership, source maps) never parse text.
"""

from __future__ import annotations

import ast
import copy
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
class Closure(Expr):
    params: list[Pat] = field(default_factory=list)
    body: RExpr


@dataclass(kw_only=True)
class IfX(Expr):
    cond: RExpr
    then: RExpr
    other: RExpr


@dataclass(kw_only=True)
class BlockX(Expr):
    stmts: list[RStmt] = field(default_factory=list)
    tail: RExpr | None = None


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
class CloneX(Expr):
    operand: RExpr


@dataclass(kw_only=True)
class TodoX(Expr):
    marker: str


RExpr = (
    Lit | Var | Path | Attr | Index | Call | Method | Macro | Un | Bin | Cast | Ref | Deref
    | Closure | IfX | BlockX | TupleX | ArrayX | StructLit | RangeX | CloneX | Template | TodoX
)  # fmt: skip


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
    pass


@dataclass
class Continue(Node):
    pass


@dataclass
class IfS(Node):
    cond: RExpr
    then: list[RStmt]
    other: list[RStmt] | None = None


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
)


# -- items ------------------------------------------------------------------------------
@dataclass
class FieldDef(Node):
    name: str
    ty: RType
    doc: list[str] = field(default_factory=list)
    attrs: list[str] = field(default_factory=list)


@dataclass
class Struct(Node):
    name: str
    fields: list[FieldDef]
    derives: list[str]
    doc: list[str] = field(default_factory=list)
    attrs: list[str] = field(default_factory=list)
    vis: str = "pub "
    tuple_inner: RType | None = None  # NewType: `struct X(pub T);`


@dataclass
class Variant(Node):
    name: str
    doc: list[str] = field(default_factory=list)
    attrs: list[str] = field(default_factory=list)
    payload: RType | None = None
    discriminant: str | None = None


@dataclass
class EnumDef(Node):
    name: str
    variants: list[Variant]
    derives: list[str]
    doc: list[str] = field(default_factory=list)
    attrs: list[str] = field(default_factory=list)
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


@dataclass
class TodoItem(Node):
    """A TODO in item position (Rust has no todo!() there): rendered as a line comment."""

    marker: str


@dataclass
class CommentItem(Node):
    lines: list[str]


Item = Struct | EnumDef | Function | Const | TypeAlias | TodoItem | CommentItem


@dataclass
class Module:
    doc: list[str] = field(default_factory=list)
    uses: list[str] = field(default_factory=list)
    items: list[Item] = field(default_factory=list)
    vendored_runtime: bool = False


# -- small builders ---------------------------------------------------------------------
def lit(kind: str, value: LitValue, ty: RType, span: Span | None = None) -> Lit:
    return Lit(kind=kind, value=value, ty=ty, span=span)


def method(
    recv: RExpr, name: str, *args: RExpr, ty: RType = UNKNOWN, turbofish: RType | None = None
) -> Method:
    return Method(recv=recv, name=name, args=list(args), turbofish=turbofish, ty=ty, span=recv.span)


def rt(name: str, *args: RExpr, ty: RType = UNKNOWN) -> Call:
    """Call into the python2rust-rt runtime crate (imported as `rt`)."""
    return Call(func=Path(path=f"rt::{name}"), args=list(args), ty=ty)


def is_place(e: RExpr) -> bool:
    return isinstance(e, (Var, Attr, Index)) or (isinstance(e, Deref) and is_place(e.operand))


def dup(e: RExpr) -> RExpr:
    """An independent copy: passes mutate nodes in place, so a node must never appear twice."""
    return copy.deepcopy(e)


def lit_int(e: object) -> int | None:
    """The value of an integer literal, else None."""
    if isinstance(e, Lit) and e.kind == "int" and isinstance(e.value, int):
        return e.value
    return None
