"""Cross-module symbol table for project mode: what each translated module exports.

A module's `ModuleSymbols` holds the definitions other modules may import (function signatures,
models, enums, constants, exception classes, type aliases), the Rust type names it defines (so an
importer can `use` the types a signature mentions), and its re-exports (`from .x import y` in an
`__init__.py`). `ProjectIndex.lookup` follows re-export chains.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..ir import nodes as ir
from ..ir.rtypes import RType
from ..lower.context import ConstInfo, Ctx, EnumInfo, FuncSig, ModelInfo
from .names import mangle


@dataclass
class ModuleSymbols:
    name: str
    is_package: bool = False
    sigs: dict[str, FuncSig] = field(default_factory=dict)
    models: dict[str, ModelInfo] = field(default_factory=dict)
    enums: dict[str, EnumInfo] = field(default_factory=dict)
    consts: dict[str, ConstInfo] = field(default_factory=dict)
    exceptions: dict[str, str | None] = field(default_factory=dict)
    aliases: dict[str, RType] = field(default_factory=dict)
    alias_meta: dict[str, list] = field(default_factory=dict)  # Annotated metadata of aliases
    types: set[str] = field(default_factory=set)  # Rust type names defined in this module
    lit_enums: dict[str, dict[object, str]] = field(default_factory=dict)
    unions: dict[str, list[tuple[str, RType]]] = field(default_factory=dict)
    reexports: dict[str, tuple[str, str]] = field(default_factory=dict)  # local -> (module, name)
    has_init: bool = False  # the module has import-time code: `py2rs_module_init()` exists


@dataclass(frozen=True)
class Symbol:
    """A resolved import target: `kind` is func/model/enum/const/exception/alias/module."""

    kind: str
    module: str  # the defining module (for kind "module": the module itself)
    name: str
    obj: Any = None


@dataclass
class ProjectIndex:
    """All modules of a project (known up front) and the symbols of those already translated."""

    names: set[str]  # dotted names of every module and package
    packages: set[str] = field(default_factory=set)
    modules: dict[str, ModuleSymbols] = field(default_factory=dict)
    catchable: set[str] = field(
        default_factory=set
    )  # exception classes caught anywhere in the project

    @property
    def roots(self) -> set[str]:
        return {n.split(".")[0] for n in self.names}

    def rust_path(self, module: str) -> str:
        return "::".join(["crate", *(mangle(p) for p in module.split("."))])

    def lookup(
        self, module: str, name: str, _seen: frozenset[tuple[str, str]] = frozenset()
    ) -> Symbol | None:
        """Resolve `name` in `module`, following re-exports; a submodule counts as a symbol."""
        if (module, name) in _seen:
            return None
        syms = self.modules.get(module)
        if syms is not None:
            for kind, table in (
                ("func", syms.sigs), ("model", syms.models), ("enum", syms.enums),
                ("const", syms.consts), ("exception", syms.exceptions), ("alias", syms.aliases),
            ):  # fmt: skip
                if name in table:
                    return Symbol(kind, module, name, table[name])
            if name in syms.reexports:
                origin, original = syms.reexports[name]
                return self.lookup(origin, original, _seen | {(module, name)})
        if f"{module}.{name}" in self.names:
            return Symbol("module", f"{module}.{name}", name)
        return None


@dataclass(frozen=True)
class ProjectContext:
    """What a single translation needs to know about the project it belongs to."""

    index: ProjectIndex
    module: str  # dotted name of the module being translated
    is_package: bool = False

    def absolute(self, module: str | None, level: int) -> str | None:
        """Resolve a (possibly relative) `from` import to a dotted module name."""
        if level == 0:
            return module or ""
        parts = self.module.split(".")
        base = parts if self.is_package else parts[:-1]
        if level - 1 > len(base):
            return None
        base = base[: len(base) - (level - 1)]
        return ".".join([*base, *([module] if module else [])])


def export_symbols(ctx: Ctx, module: ir.Module, project: ProjectContext) -> ModuleSymbols:
    """Snapshot what the translated module defines (imports are excluded; re-exports are tracked)."""

    def mine(table: dict) -> dict:
        return {k: v for k, v in table.items() if k not in ctx.imported_names}

    types = {i.name for i in module.items if isinstance(i, ir.Struct | ir.EnumDef | ir.TypeAlias)}
    return ModuleSymbols(
        name=project.module,
        is_package=project.is_package,
        sigs=mine(ctx.sigs),
        models=mine(ctx.models),
        enums=mine(ctx.enums),
        consts=mine(ctx.consts),
        exceptions=mine(ctx.exceptions),
        aliases=mine(ctx.aliases),
        alias_meta=mine(ctx.alias_meta),
        types=types,
        lit_enums=dict(ctx.lit_enums),
        unions=dict(ctx.unions),
        reexports=dict(ctx.reexports),
        has_init=any(
            isinstance(i, ir.Function) and i.name == "py2rs_module_init" for i in module.items
        ),
    )
