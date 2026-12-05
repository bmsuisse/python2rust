"""Typed IR for Rust items. Function bodies hold already-lowered statement text."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Field:
    name: str
    ty: str
    doc: list[str] = field(default_factory=list)
    attrs: list[str] = field(default_factory=list)


@dataclass
class Struct:
    name: str
    fields: list[Field]
    derives: list[str]
    doc: list[str] = field(default_factory=list)
    attrs: list[str] = field(default_factory=list)
    vis: str = "pub "


@dataclass
class Variant:
    name: str
    doc: list[str] = field(default_factory=list)
    attrs: list[str] = field(default_factory=list)
    payload: str | None = None
    discriminant: str | None = None


@dataclass
class EnumDef:
    name: str
    variants: list[Variant]
    derives: list[str]
    doc: list[str] = field(default_factory=list)
    attrs: list[str] = field(default_factory=list)
    vis: str = "pub "


@dataclass
class Param:
    name: str
    ty: str
    mutable: bool = False


@dataclass
class Function:
    name: str
    params: list[Param]
    ret: str | None
    body: list[str]
    doc: list[str] = field(default_factory=list)
    vis: str = "pub "
    is_async: bool = False


@dataclass
class Const:
    name: str
    ty: str
    value: str
    kind: str = "const"  # "const" or "static"
    vis: str = "pub "
    doc: list[str] = field(default_factory=list)


@dataclass
class TypeAlias:
    name: str
    target: str
    vis: str = "pub "


@dataclass
class Raw:
    """Pre-rendered text: comments, TODO stubs, generated helper functions."""

    lines: list[str]


Item = Struct | EnumDef | Function | Const | TypeAlias | Raw


@dataclass
class Module:
    doc: list[str] = field(default_factory=list)
    uses: list[str] = field(default_factory=list)
    items: list[Item] = field(default_factory=list)
