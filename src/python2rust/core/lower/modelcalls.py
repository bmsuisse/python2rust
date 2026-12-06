"""Pydantic helpers (model_dump / model_dump_json / model_validate / model_copy) and extra str methods."""

from __future__ import annotations

import ast

from ..ir import nodes as ir
from ..ir.rtypes import INT, STR, VALUE, RType, T, peel
from .calls import CallLowerer, KwBag, expect, lit_str
from .context import ModelInfo
from .lowerer import Unsupported

DUMPS = ("model_dump", "model_dump_json", "model_copy")
VALIDATES = ("model_validate", "model_validate_json")
SERIALISABLE = "serialisable"


def _flag(node: ast.expr | None) -> bool | None:
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, bool):
        return node.value
    raise Unsupported("PY2RS019", "a computed flag argument", node)


class ModelCalls(CallLowerer):
    def _call_attr(self, node: ast.Call, f: ast.Attribute) -> ir.RExpr:
        owner = f.value
        if (
            f.attr in VALIDATES
            and isinstance(owner, ast.Name)
            and owner.id in self.ctx.models
            and not self.lookup(owner.id)
        ):
            return self._validate(node, self.ctx.models[owner.id], f.attr)
        if f.attr in DUMPS:
            recv = self.expr(owner)
            model = self.ctx.model_by_rust(peel(recv.ty).name)
            if model is not None:
                return self._model_method(node, recv, model, f.attr)
        return super()._call_attr(node, f)

    def _validate(self, node: ast.Call, model: ModelInfo, attr: str) -> ir.RExpr:
        if model.unchecked:  # accepting what Pydantic rejects would be silently wrong
            raise Unsupported(
                "PY2RS017",
                f"{model.rust}.{attr}(): constraints/validators are not enforced by serde",
                node,
            )
        if len(node.args) != 1 or node.keywords:
            raise Unsupported("PY2RS019", f"{attr}() with options", node)
        if model.inexact:  # some field of the model is not validated exactly like Pydantic
            self.drift(
                "PY2RS043", node, f"{model.rust}.{attr}() differs from Pydantic for some inputs"
            )
        arg = self.expr(node.args[0])
        if attr == "model_validate_json":
            fn, source = "serde_json::from_str", self.as_str(arg)
        else:
            fn, source = "serde_json::from_value", self.coerce(arg, VALUE)
        ty = T(model.rust)
        parsed = ir.Call(func=ir.Path(path=f"{fn}::<{model.rust}>"), args=[source])
        to_error = ir.Closure(
            params=[ir.PVar("e")],
            body=ir.rt("validation_error", ir.Ref(operand=ir.Var(name="e"))),
        )
        result = ir.method(parsed, "map_err", to_error)
        if self.catches("ValidationError"):
            return self.question(result, ty, node)
        self.drift("PY2RS045", node, "ValidationError becomes a panic outside a try")
        return ir.rt("or_panic", result, ty=ty)

    def _model_method(
        self, node: ast.Call, recv: ir.RExpr, model: ModelInfo, attr: str
    ) -> ir.RExpr:
        if node.args:
            raise Unsupported("PY2RS019", f"{attr}() with positional arguments", node)
        kw = KwBag(node)
        if attr == "model_copy":
            out = self._copy(node, recv, model, kw.get("update"), kw.get("deep"))
        else:
            out = self._dump(node, recv, model, attr, kw)
        kw.finish(node)
        return out

    def _copy(
        self,
        node: ast.Call,
        recv: ir.RExpr,
        model: ModelInfo,
        update: ast.expr | None,
        deep: ast.expr | None,
    ) -> ir.RExpr:
        ty = T(model.rust)
        base = ir.CloneX(operand=recv, ty=ty)
        if update is None:
            return base
        if not isinstance(update, ast.Dict) or not all(
            isinstance(k, ast.Constant) and k.value in model.fields for k in update.keys
        ):
            raise Unsupported(
                "PY2RS019", "model_copy(update=) needs a literal dict of fields", node
            )
        parts = []
        for key, value in zip(update.keys, update.values, strict=True):
            assert isinstance(key, ast.Constant)
            info = model.fields[str(key.value)]
            parts.append((info.rust, self.coerce(self.expr(value), info.ty)))
        return ir.StructLit(name=model.rust, fields=parts, base=base, ty=ty)

    def _dump(
        self, node: ast.Call, recv: ir.RExpr, model: ModelInfo, attr: str, kw: KwBag
    ) -> ir.RExpr:
        mode, by_alias = kw.get("mode"), _flag(kw.get("by_alias"))
        exclude_none = _flag(kw.get("exclude_none"))
        if mode is not None and not (
            isinstance(mode, ast.Constant) and mode.value in ("json", "python")
        ):
            raise Unsupported("PY2RS019", f"{attr}() with a computed mode", node)
        wants_alias = self.ctx.cfg.profile == "fastapi"  # how the struct serialises
        if model.aliased and bool(by_alias) != wants_alias:
            raise Unsupported(
                "PY2RS019", f"{attr}(by_alias={bool(by_alias)}) on this aliased model", node
            )
        if model.binary:
            raise Unsupported("PY2RS019", f"{attr}() of bytes fields (base64 vs array)", node)
        message = f"{SERIALISABLE} model"
        source = self.ref_of(recv)
        if attr == "model_dump_json" and not exclude_none:
            text = ir.Call(func=ir.Path(path="serde_json::to_string"), args=[source])
            return expect(text, message, STR)
        value = expect(
            ir.Call(func=ir.Path(path="serde_json::to_value"), args=[source]), message, VALUE
        )
        if exclude_none:
            value = ir.rt("strip_none", value, ty=VALUE)
        if attr == "model_dump_json":
            return ir.method(value, "to_string", ty=STR)
        return value

    # -- str methods beyond the basics ----------------------------------------------------
    def _rt_str(
        self, name: str, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], ty: RType
    ) -> ir.RExpr:
        return ir.rt(name, self.as_str(s), *[self.as_str(a) for a in args], ty=ty)

    def m_str_casefold(
        self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self.drift("PY2RS044", node, "casefold()")
        return self._rt_str("casefold", node, s, self._argc(node, args, 0), STR)

    def m_str_get_secret_value(
        self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        return ir.CloneX(operand=s, ty=STR) if ir.is_place(s) else s

    def m_str_partition(
        self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        triple = T("tuple", STR, STR, STR)
        return self._rt_str("partition", node, s, self._argc(node, args, 1), triple)

    def m_str_rpartition(
        self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        triple = T("tuple", STR, STR, STR)
        return self._rt_str("rpartition", node, s, self._argc(node, args, 1), triple)

    def m_str_index(self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        call = self._rt_str("try_str_index", node, s, self._argc(node, args, 1), INT)
        if self.catches("ValueError"):
            return self.question(call, INT, node)
        self.drift("PY2RS045", node, "index() panics instead of raising ValueError")
        return ir.rt("or_panic", call, ty=INT)

    def m_str_zfill(self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        (width,) = self._argc(node, args, 1)
        return ir.rt("zfill", self.as_str(s), width, ty=STR)

    def _justify(self, name: str, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr]) -> ir.RExpr:
        args = self._argc(node, args, 1, 2)
        fill = self.as_str(args[1]) if len(args) == 2 else ir.Ref(operand=lit_str(" "), elide=True)
        return ir.rt(name, self.as_str(s), args[0], fill, ty=STR)

    def m_str_ljust(self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        return self._justify("ljust", node, s, args)

    def m_str_rjust(self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        return self._justify("rjust", node, s, args)

    def m_str_title(self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        self.drift("PY2RS044", node, "title()")
        return self._rt_str("title", node, s, self._argc(node, args, 0), STR)

    def m_str_capitalize(
        self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self.drift("PY2RS044", node, "capitalize()")
        return self._rt_str("capitalize", node, s, self._argc(node, args, 0), STR)
