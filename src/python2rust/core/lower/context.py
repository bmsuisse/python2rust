"""Module-level translation context: symbol tables, imports and source comments."""

from __future__ import annotations

import ast
import io
import tokenize
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ..config import Config
from ..diagnostics import Collector
from ..ir import nodes as ir

if TYPE_CHECKING:
    from ..frontend.symbols import ProjectContext, Symbol
    from .fastapi import RouteInfo, RouterInfo

from ..frontend.names import mangle
from ..ir.rtypes import BOOL, BYTES, FLOAT, INT, MAP, STR, UNIT, UNKNOWN, VALUE, RType, T, option

# Imports the type system consumes itself: they never produce output or diagnostics.
CONSUMED_MODULES = frozenset(
    {
        "__future__", "typing", "typing_extensions", "dataclasses", "enum", "pydantic",
        "pydantic_settings", "collections.abc", "abc", "types", "annotated_types", "pytest",
        "unittest", "doctest", "contextlib", "logging", "structlog",
    }
)  # fmt: skip


def parse_type_spec(spec: str) -> RType:
    """Library-map `returns`: int float str bool value bytes unit, option:X, vec:X, map:K:V, tuple:A:B, type:<rust>."""
    base = {
        "int": INT, "float": FLOAT, "str": STR, "bool": BOOL, "value": VALUE, "bytes": BYTES,
        "unit": UNIT,
    }  # fmt: skip
    if spec in base:
        return base[spec]
    if spec.startswith("option:"):
        return option(parse_type_spec(spec[7:]))
    if spec.startswith("vec:"):
        return T("Vec", parse_type_spec(spec[4:]))
    if spec.startswith("tuple:"):
        rest = spec[6:]
        head, _, tail = rest.partition(":")
        if head and tail:
            return T("tuple", parse_type_spec(head), parse_type_spec(tail))
    if spec.startswith("map:"):
        rest = spec[4:]
        head, _, tail = rest.partition(":")
        if head and tail:
            return T(MAP, parse_type_spec(head), parse_type_spec(tail))
    if spec.startswith("type:"):
        return T(spec[5:])
    return UNKNOWN


@dataclass
class ParamSig:
    name: str
    rust: str
    ty: RType
    conv: str = ""  # "" by value, "&" shared borrow, "&mut" mutable borrow
    default: ast.expr | None = None
    kind: str = "pos"  # "pos" | "kwonly" | "vararg" | "kwarg"
    mutable: bool = False


@dataclass
class FuncSig:
    name: str
    rust: str
    params: list[ParamSig]
    ret: RType
    fallible: bool = False  # an exception can escape: the Rust function returns Result
    raises: frozenset[str] = frozenset()  # exception classes that can escape (callers use it)
    propagates: frozenset[str] = frozenset()  # built-in errors reported as Result (lowering)
    is_async: bool = False


@dataclass
class FieldInfo:
    py_name: str
    rust: str
    ty: RType
    default: ir.RExpr | None  # Rust expression used when the field is omitted, None if required


@dataclass
class MethodInfo:
    name: str
    rust: str
    sig: FuncSig
    mutates_self: bool = False
    is_static: bool = False
    is_property: bool = False


@dataclass
class ModelInfo:
    rust: str
    fields: dict[str, FieldInfo] = field(default_factory=dict)
    ir_fields: list = field(default_factory=list)  # ir.FieldDef copies, for subclasses
    newtype: RType | None = None
    source: str = "model"  # model | dataclass | typeddict | namedtuple | class
    unchecked: bool = False  # something Pydantic does is not translated (validators, options)
    validated: bool = False  # constraints/transforms: a struct literal would skip them
    config: object = None  # validation.ModelFlags, inherited by subclasses
    frozen: bool = False  # attribute assignment raises in Python (frozen model/dataclass)
    dirty: bool = False  # not clean: a TODO or unenforced behaviour (subclasses inherit it)
    methods: dict[str, MethodInfo] = field(default_factory=dict)
    init_sig: FuncSig | None = None
    consts: dict[str, tuple[str, RType]] = field(default_factory=dict)  # py_name -> (RUST_NAME, ty)
    traits: list[str] = field(default_factory=list)  # Python names of traits implemented
    init_node: ast.FunctionDef | None = None  # kept for subclass super().__init__(...) expansion
    method_nodes: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = field(default_factory=dict)
    inexact: bool = False  # parsing differs from Pydantic for some inputs (drift on a field)
    aliased: bool = False  # some field's wire name differs from its Python name
    binary: bool = False  # has bytes fields


@dataclass
class TraitInfo:
    rust: str
    methods: dict[str, MethodInfo] = field(default_factory=dict)
    abstract_methods: set[str] = field(default_factory=set)
    init_fields: dict[str, FieldInfo] = field(default_factory=dict)
    init_node: ast.FunctionDef | None = None
    method_nodes: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = field(default_factory=dict)


@dataclass
class EnumInfo:
    rust: str
    members: dict[str, str] = field(default_factory=dict)  # python member -> Rust variant


@dataclass
class ConstInfo:
    rust: str  # the path expression, e.g. `LIMIT` or `&*TABLE`
    ty: RType
    borrowed: bool = False  # const/static item: already `&T`, converted when moved
    accessor: str | None = None  # a module value read through `accessor()` (import that name)
    literal: int | float | str | bool | None = None  # literal value when known (for Field bounds)


@dataclass
class Ctx:
    cfg: Config
    col: Collector
    sigs: dict[str, FuncSig] = field(default_factory=dict)
    models: dict[str, ModelInfo] = field(default_factory=dict)
    traits: dict[str, TraitInfo] = field(default_factory=dict)
    enums: dict[str, EnumInfo] = field(default_factory=dict)
    lit_enums: dict[str, dict[object, str]] = field(
        default_factory=dict
    )  # rust enum -> value -> variant
    unions: dict[str, list[tuple[str, RType]]] = field(default_factory=dict)  # untagged enums
    aliases: dict[str, RType] = field(default_factory=dict)
    consts: dict[str, ConstInfo] = field(default_factory=dict)
    imports: dict[str, str] = field(default_factory=dict)  # local name -> dotted original
    opaque: set[str] = field(default_factory=set)  # names imported through import_map
    uses: list[str] = field(default_factory=list)  # `use` lines from import_map
    tests: list = field(default_factory=list)  # tests.TestEntry rows
    exceptions: dict[str, str | None] = field(default_factory=dict)  # exception class -> parent
    orm_bases: set[str] = field(default_factory=set)  # SQLAlchemy DeclarativeBase / SQLModel bases
    project: ProjectContext | None = None  # set in project mode
    module_aliases: dict[str, str] = field(default_factory=dict)  # local name -> project module
    imported_names: set[str] = field(default_factory=set)  # names that came from project imports
    reexports: dict[str, tuple[str, str]] = field(default_factory=dict)  # local -> (module, name)
    unresolved: dict[str, int] = field(default_factory=dict)  # missing project module -> count
    imports_unmapped: dict[str, int] = field(
        default_factory=dict
    )  # root module -> unmapped imports
    features: set[str] = field(default_factory=set)  # python2rust-rt features the output needs
    loggers: set[str] = field(default_factory=set)  # module-level names bound to a logger
    init_deps: list[str] = field(default_factory=list)  # project modules imported, in import order
    volatile: set[str] = field(default_factory=set)  # module names assigned more than once
    async_entry: bool = False  # the module script calls asyncio.run
    value_steps: dict[str, tuple[str, object, int]] = field(default_factory=dict)  # name -> step
    status: dict[str, bool] = field(default_factory=dict)  # module item -> own clean
    status_mod: dict[str, bool] = field(default_factory=dict)  # ... ignoring the i64 model limit
    model_names: set[str] = field(default_factory=set)
    mutated_globals: set[str] = field(default_factory=set)  # module names that functions mutate
    templates: int = 0  # ir.Template uses: the one place user-supplied Rust text enters the IR
    schemas: list[str] = field(default_factory=list)  # Rust names deriving ToSchema (for api_docs)
    alias_meta: dict[str, list[ast.expr]] = field(
        default_factory=dict
    )  # Annotated[...] metadata of aliases
    fastapi_imports: dict[str, str] = field(default_factory=dict)  # local name -> FastAPI symbol
    routers: dict[str, RouterInfo] = field(default_factory=dict)  # var name -> fastapi.RouterInfo
    routes: list[RouteInfo] = field(default_factory=list)  # fastapi.RouteInfo list in source order
    _comments: list[tuple[int, str]] = field(default_factory=list)

    def load_comments(self) -> None:
        """Collect whole-line comments so they can be re-attached before the next statement."""
        try:
            tokens = list(tokenize.generate_tokens(io.StringIO(self.col.source).readline))
        except tokenize.TokenError, SyntaxError:
            return
        lines = self.col.source.splitlines()
        for tok in tokens:
            if tok.type == tokenize.COMMENT and lines[tok.start[0] - 1].lstrip().startswith("#"):
                text = tok.string.lstrip("#").strip()
                if not text.startswith(("!", "type:", "noqa", "fmt:")):
                    self._comments.append((tok.start[0], text))

    def take_comments(self, after: int, before: int) -> list[str]:
        """Pop (in order) the pending comments on lines strictly between `after` and `before`."""
        taken = [f"// {text}".rstrip() for line, text in self._comments if after < line < before]
        self._comments = [c for c in self._comments if not after < c[0] < before]
        return taken

    def derives(self, *base: str, schema: bool = True) -> list[str]:
        """Derive list for a generated type; adds ToSchema when schema generation is on."""
        out = list(base)
        if schema and self.cfg.schema_enabled:
            out.append("ToSchema")
        return out

    def model_by_rust(self, rust: str) -> ModelInfo | None:
        return next((m for m in self.models.values() if m.rust == rust), None)

    def trait_by_rust(self, rust: str) -> TraitInfo | None:
        return next((t for t in self.traits.values() if t.rust == rust), None)

    def trait_obj_ty(self, rust: str) -> RType:
        """Dynamic trait object handle type (`Rc<dyn T>` / `Arc<dyn T>` / `Box<dyn T>`)."""
        if self.cfg.shared == "arc":
            return T("std::sync::Arc", T(f"dyn {rust}"))
        if self.cfg.shared == "off":
            return T("Box", T(f"dyn {rust}"))
        return T("std::rc::Rc", T(f"dyn {rust}"))

    def project_member(self, dotted_name: str) -> tuple[Symbol, str] | None:
        """`m.func` / `a.b.c.func` through an imported project module: (symbol, Rust path prefix)."""
        parts = dotted_name.split(".")
        target = self.module_aliases.get(parts[0])
        if self.project is None or target is None or len(parts) < 2:
            return None
        middle = parts[1:-1]
        sym = self.project.index.lookup(".".join([target, *middle]), parts[-1])
        if sym is None:
            return None
        return sym, "::".join(mangle(p) for p in [parts[0], *middle])

    def import_consumed(self, module: str, name: str = "") -> bool:
        """Does the type system, a mapped type or the library map consume this import?"""
        if module in CONSUMED_MODULES or module.split(".")[0] == "pydantic":
            return True
        if (
            module in ("sqlalchemy.orm", "sqlalchemy")
            and name in ("DeclarativeBase", "Mapped", "mapped_column")
        ) or (module == "sqlmodel" and name in ("SQLModel", "Field")):
            return True
        if (name or module.split(".")[-1]) in self.cfg.type_map:
            return True
        full = f"{module}.{name}" if name else module
        return any(k == full or k.startswith(full + ".") for k in self.cfg.library_map)

    def set_status(self, name: str, start: tuple[int, int, int], extra: bool = True) -> None:
        """Record whether the module item `name` (lowered since `start`) is clean on its own."""
        self.status[name] = extra and self.col.clean_since(start)
        self.status_mod[name] = extra and self.col.clean_since(start, modulo_int_range=True)

    def library_entry(self, dotted_name: str) -> dict[str, str] | None:
        lib = self.cfg.library_map
        return lib.get(self.resolve(dotted_name)) or lib.get(dotted_name)

    def library_type(self, entry: dict[str, str]) -> RType:
        returns = entry.get("returns", "")
        if returns.startswith("future"):  # "future" or "future:int": awaitable library call
            return T(
                "Future", parse_type_spec(returns.partition(":")[2]) if ":" in returns else UNIT
            )
        return parse_type_spec(returns)

    def resolve(self, dotted: str) -> str:
        """Resolve the first component of a dotted name through the import table."""
        head, _, rest = dotted.partition(".")
        base = self.imports.get(head, head)
        return f"{base}.{rest}" if rest else base
