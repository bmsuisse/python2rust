"""Imports that resolve inside the project: bring symbols into the module's tables and `use` them."""

from __future__ import annotations

import ast
import dataclasses

from ..ir import nodes as ir
from ..ir.rtypes import RType
from ..lower.context import Ctx
from ..lower.funcs import todo_item
from .names import const_name, fn_name
from .symbols import ModuleSymbols, Symbol


def _type_names(ty: RType) -> set[str]:
    return {ty.name} | {n for a in ty.args for n in _type_names(a)}


def _signature_types(sym: Symbol) -> set[str]:
    """Rust type names mentioned by an imported symbol (so the importer can `use` them too)."""
    obj = sym.obj
    out: set[str] = set()
    if sym.kind == "func":
        out |= _type_names(obj.ret)
        for p in obj.params:
            out |= _type_names(p.ty)
    elif sym.kind == "model":
        out |= {obj.rust}
        for f in obj.fields.values():
            out |= _type_names(f.ty)
        if obj.newtype is not None:
            out |= _type_names(obj.newtype)
    elif sym.kind == "enum":
        out.add(obj.rust)
    elif sym.kind in ("alias", "const"):
        out |= _type_names(obj if sym.kind == "alias" else obj.ty)
    return out


def _use(ctx: Ctx, module: str, rust_name: str, alias: str | None = None) -> None:
    proj = ctx.project
    assert proj is not None
    path = f"{proj.index.rust_path(module)}::{rust_name}"
    line = f"{'pub ' if proj.is_package else ''}use {path}{f' as {alias}' if alias else ''};"
    if line not in ctx.uses:
        ctx.uses.append(line)


def use_defaults(ctx: Ctx, sym: Symbol) -> None:
    """A struct literal built here may call the `default_*` helpers of the model's home module."""
    for f in sym.obj.fields.values():
        d = f.default
        if (
            isinstance(d, ir.Call)
            and isinstance(d.func, ir.Path)
            and d.func.path.startswith("default_")
        ):
            _use(ctx, sym.module, d.func.path)


def _merge_enums(ctx: Ctx, home: ModuleSymbols) -> None:
    ctx.lit_enums.update(home.lit_enums)
    ctx.unions.update(home.unions)


def bring_in(ctx: Ctx, sym: Symbol, local: str) -> None:
    """Make `sym` visible in this module under `local` (tables + a `use`)."""
    proj = ctx.project
    assert proj is not None
    home = proj.index.modules.get(sym.module)
    obj = sym.obj
    ctx.imported_names.add(local)
    ctx.reexports[local] = (sym.module, sym.name)
    if sym.kind == "module":
        ctx.module_aliases[local] = sym.module
        last = sym.module.split(".")[-1]
        parent = sym.module.rpartition(".")[0]
        _use(ctx, parent, fn_name(last), None if local == last else local) if parent else None
        return
    assert home is not None
    if sym.kind == "func":
        rust = fn_name(local) if local != sym.name else obj.rust
        ctx.sigs[local] = dataclasses.replace(obj, rust=rust)
        _use(ctx, sym.module, obj.rust, None if rust == obj.rust else rust)
    elif sym.kind == "model":
        ctx.models[local] = obj
        use_defaults(ctx, sym)
    elif sym.kind == "enum":
        ctx.enums[local] = obj
    elif sym.kind == "const":
        ctx.consts[local] = obj
        _use(ctx, sym.module, obj.accessor or const_name(sym.name))
    elif sym.kind == "exception":
        ctx.exceptions[local] = obj
        _use(ctx, sym.module, const_name(sym.name))
    elif sym.kind == "alias":
        ctx.aliases[local] = obj
        if sym.name in home.alias_meta:
            ctx.alias_meta[local] = home.alias_meta[sym.name]
    sig_types = _signature_types(sym)
    for ty in sorted(sig_types & home.types):  # types the signature mentions
        _use(ctx, sym.module, ty)
    for mname, minfo in home.models.items():
        if minfo.rust in sig_types and mname not in ctx.models:
            ctx.models[mname] = minfo
            ctx.imported_names.add(mname)
    for ename, einfo in home.enums.items():
        if einfo.rust in sig_types and ename not in ctx.enums:
            ctx.enums[ename] = einfo
            ctx.imported_names.add(ename)
    _merge_enums(ctx, home)


def unresolved(ctx: Ctx, node: ast.AST, what: str) -> ir.Item:
    module = what.split(" ")[0]
    ctx.unresolved[module] = ctx.unresolved.get(module, 0) + 1
    return todo_item(ctx, "PY2RS055", node, f"import {what}", "import")


def note_dependency(ctx: Ctx, module: str) -> None:
    """Python runs the import-time code of a module (and its parent packages) when it is imported."""
    assert ctx.project is not None
    parts = module.split(".")
    for i in range(1, len(parts) + 1):
        prefix = ".".join(parts[:i])
        if prefix in ctx.project.index.names and prefix not in ctx.init_deps:
            ctx.init_deps.append(prefix)


def project_import(
    ctx: Ctx, node: ast.Import | ast.ImportFrom, alias: ast.alias
) -> list[ir.Item] | None:
    """Items for one imported name, or None when it is not a project import."""
    proj = ctx.project
    if proj is None:
        return None
    index = proj.index
    if isinstance(node, ast.ImportFrom):
        module = proj.absolute(node.module, node.level)
        if module is None:
            return [
                unresolved(
                    ctx, node, f"{'.' * node.level}{node.module or ''} (beyond the project root)"
                )
            ]
        if module in index.names:
            note_dependency(ctx, module)
        if module not in index.names:
            if node.level == 0 and module.split(".")[0] not in index.roots:
                return None
            return [unresolved(ctx, node, f"{module} (module is not in the project)")]
        if alias.name == "*":
            return [unresolved(ctx, node, f"{module}.* (star imports are not resolved)")]
        sym = index.lookup(module, alias.name)
        if sym is None:
            return [unresolved(ctx, node, f"{module}.{alias.name} (not defined by {module})")]
        if sym.kind == "module":  # `from app import tool` imports the module app.tool
            note_dependency(ctx, f"{module}.{alias.name}")
        bring_in(ctx, sym, alias.asname or alias.name)
        return []
    name = alias.name
    if name not in index.names:
        return (
            None
            if name.split(".")[0] not in index.roots
            else [unresolved(ctx, node, f"{name} (module is not in the project)")]
        )
    note_dependency(ctx, name)
    if alias.asname:
        ctx.module_aliases[alias.asname] = name
        ctx.imported_names.add(alias.asname)
        path = f"{index.rust_path(name)}"
        ctx.uses.append(f"use {path} as {alias.asname};")
        return []
    root = name.split(".")[0]  # `import a.b.c` binds `a`
    ctx.module_aliases[root] = root
    ctx.imported_names.add(root)
    line = f"use {index.rust_path(root)};"
    if line not in ctx.uses:
        ctx.uses.append(line)
    return []
