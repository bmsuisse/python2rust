"""Call lowering: local functions, model construction, builtins, library map, str/list/dict/set methods."""

from __future__ import annotations

import ast
import dataclasses
import re

from ..frontend.symbols import Symbol
from ..ir import nodes as ir
from ..ir.rtypes import (
    BOOL,
    BYTES,
    FLOAT,
    INT,
    MAP,
    SET,
    SHARED,
    STR,
    UNIT,
    UNKNOWN,
    VALUE,
    RType,
    T,
    arg,
    is_copy,
    option,
    peel,
    trait_name_of,
    unify,
)
from ..ir.types import dotted
from ..passes.raises import kind_ref
from . import fstrings
from .context import FuncSig, ModelInfo, ParamSig
from .exprs import ExprLowerer
from .lowerer import Unsupported, bin_, int_lit, is_none, not_

KIND = {
    "String": "str", "Vec": "list", MAP: "dict", SET: "set", "serde_json::Value": "value",
    "rt::re::Match": "match", "rt::Digest": "digest", "rt::re::Pattern": "pattern",
    "std::path::PathBuf": "path", "rt::ParsedUrl": "parsedurl",
    "chrono::DateTime<chrono::Utc>": "datetime", "chrono::NaiveDate": "date",
    "chrono::Duration": "timedelta",
    "reqwest::Response": "httpresp", "reqwest::blocking::Response": "httpresp_sync",
    "polars::prelude::DataFrame": "df",
    "duckdb::Connection": "duckdb",
    "rusqlite::Connection": "sqlite",
    "sqlx::PgPool": "pgpool",
    "sqlx::PgConnection": "pgconn",
    "sqlx::pool::PoolConnection<sqlx::Postgres>": "pgconn",
    "sqlx::Transaction<'_, sqlx::Postgres>": "pgconn",
    "postgres::Client": "pgsync",
    "tokio::task::JoinHandle": "task",
    "std::sync::Arc<tokio::sync::Mutex<()>>": "asynclock",
    "std::sync::Arc<tokio::sync::Semaphore>": "asyncsem",
    "std::sync::Arc<tokio::sync::Notify>": "asyncevent",
}  # fmt: skip
LOG_LEVELS = {
    "debug": "debug", "info": "info", "warning": "warn", "warn": "warn",
    "error": "error", "exception": "error", "critical": "error", "fatal": "error",
}  # fmt: skip
PERCENT = re.compile(r"%%|%[sdifr]|%\w")


def lit_str(text: str) -> ir.Lit:
    return ir.lit("str", text, STR)


def expect(e: ir.RExpr, message: str, ty: RType) -> ir.RExpr:
    return ir.method(e, "expect", ir.Ref(operand=lit_str(message), elide=True), ty=ty)


def closure(names: list[str], body: ir.RExpr) -> ir.Closure:
    return ir.Closure(params=[ir.PVar(n) for n in names], body=body)


# isinstance targets -> the Rust type names that are instances of them (bool is an int in Python)
ISINSTANCE_TYPES = {
    "str": {"String"}, "int": {"i64", "bool"}, "float": {"f64"}, "bool": {"bool"},
    "list": {"Vec"}, "tuple": {"tuple"}, "dict": {MAP}, "set": {SET},
    "Mapping": {MAP}, "Sequence": {"Vec", "tuple", "String"},
    "UUID": {"uuid::Uuid"}, "datetime": {"chrono::DateTime<chrono::Utc>"},
    "date": {"chrono::NaiveDate"},
}  # fmt: skip
JSON_TESTS = {
    "str": "is_string", "int": "is_i64", "float": "is_f64", "bool": "is_boolean",
    "list": "is_array", "tuple": "is_array", "dict": "is_object", "set": "is_array",
    "Mapping": "is_object", "Sequence": "is_array",
}  # fmt: skip


def _isinstance_classes(node: ast.expr) -> list[ast.expr]:
    if isinstance(node, ast.Tuple):
        return list(node.elts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return [*_isinstance_classes(node.left), *_isinstance_classes(node.right)]
    return [node]


class KwBag:
    """Keyword arguments of a call; every keyword must be consumed or the call is a TODO."""

    def __init__(self, node: ast.Call) -> None:
        self.items = {k.arg: k.value for k in node.keywords if k.arg}
        self.used: set[str] = set()

    def get(self, name: str) -> ast.expr | None:
        if name in self.items:
            self.used.add(name)
        return self.items.get(name)

    def finish(self, node: ast.Call) -> None:
        left = sorted(set(self.items) - self.used)
        if left:
            raise Unsupported("PY2RS019", f"unsupported keyword argument {left[0]}=", node)


class CallLowerer(ExprLowerer):
    def expr_Call(self, node: ast.Call) -> ir.RExpr:
        if any(isinstance(a, ast.Starred) for a in node.args) and not any(
            k.arg is None for k in node.keywords
        ):
            callee_dotted = dotted(node.func)
            if callee_dotted and self.ctx.resolve(callee_dotted) == "asyncio.gather":
                gathered = self._lower_asyncio_gather_starred(node)
                if gathered is not None:
                    return gathered
        if any(isinstance(a, ast.Starred) for a in node.args) or any(
            k.arg is None for k in node.keywords
        ):
            raise Unsupported("PY2RS034", "argument unpacking (*xs / **kw) in a call", node)
        if isinstance(node.func, ast.Name):
            return self._call_name(node, node.func.id)
        if isinstance(node.func, ast.Attribute):
            return self._call_attr(node, node.func)
        raise Unsupported("PY2RS019", "call of a computed callee", node)

    # -- names ----------------------------------------------------------------------------
    def _call_name(self, node: ast.Call, name: str) -> ir.RExpr:
        var = self.lookup(name)
        if var:
            args = [self.expr(a) for a in node.args]
            for a in args:
                if isinstance(a, ir.Lit) and a.kind in ("int", "float"):
                    a.suffixed = True
            ret = arg(var.ty) if var.ty.name == "Fn" and var.ty.args else UNKNOWN
            return ir.Call(func=self.var(var), args=args, ty=ret)
        if name == "isinstance" and len(node.args) == 2 and not node.keywords:
            return self._isinstance(node)
        if name in self.ctx.sigs:
            return self._call_local(node, self.ctx.sigs[name])
        model = self.ctx.models.get(name)
        if model and model.newtype is not None:
            (x,) = [self.expr(a) for a in node.args]
            return ir.Call(
                func=ir.Path(path=model.rust),
                args=[self.coerce(x, model.newtype)],
                ty=T(model.rust),
            )
        if model:
            return self._construct(node, model)
        handler = getattr(self, f"b_{name}", None)
        if handler:
            kw = KwBag(node)
            result = handler(node, [self.expr(a) for a in node.args], kw)
            kw.finish(node)
            return result
        special = self._call_special_library(node, name)
        if special is not None:
            return special
        entry = self.ctx.library_entry(name)
        if entry:
            return self._library(node, entry)
        raise Unsupported("PY2RS019", f"call to unknown function {name}()", node)

    def _isinstance(self, node: ast.Call) -> ir.RExpr:
        """`isinstance(e, ValueError)` for a caught exception, or a static / JSON type check."""
        subject = self.expr(node.args[0])
        classes = _isinstance_classes(node.args[1])
        names = [dotted(c).split(".")[-1] for c in classes]
        sty = peel(subject.ty)
        known_targets = all(
            n in ISINSTANCE_TYPES or n in self.ctx.models or n in self.ctx.enums for n in names
        )
        if (
            known_targets
            and sty.known
            and (sty.name != "serde_json::Value" or all(n in JSON_TESTS for n in names))
        ):
            return self._isinstance_builtin(node, subject, names)
        if sty.name != "rt::PyError" or any(kind_ref(self.ctx, n) is None for n in names):
            raise Unsupported("PY2RS019", "isinstance() on this value", node)
        tests: list[ir.RExpr] = [
            ir.method(
                subject if i == 0 else ir.dup(subject),
                "is_a",
                ir.Ref(
                    operand=ir.Path(path=str(kind_ref(self.ctx, n))), ty=T("&", T("rt::ExcKind"))
                ),
                ty=BOOL,
            )
            for i, n in enumerate(names)
        ]
        out = tests[0]
        for t in tests[1:]:
            out = bin_("||", out, t, BOOL)
        return out

    def _isinstance_builtin(self, node: ast.Call, subject: ir.RExpr, names: list[str]) -> ir.RExpr:
        """`isinstance(x, str)` on a value whose static type decides it (or a JSON value: a test)."""
        ty = peel(subject.ty)
        if ty.name == "Option":  # None is no instance of anything
            test = self._isinstance_builtin(node, ir.Var(name="v", ty=T("&", arg(ty))), names)
            some = ir.method(subject, "as_ref")
            return ir.method(
                some, "is_some_and", ir.Closure(params=[ir.PVar("v")], body=test), ty=BOOL
            )
        tests: list[ir.RExpr] = []
        for n in names:
            if ty.name == "serde_json::Value":
                tests.append(ir.method(ir.dup(subject), JSON_TESTS[n], ty=BOOL))
            elif n in ISINSTANCE_TYPES:
                tests.append(ir.lit("bool", ty.name in ISINSTANCE_TYPES[n], BOOL))
            elif n in self.ctx.models:
                tests.append(ir.lit("bool", ty.name == self.ctx.models[n].rust, BOOL))
            else:
                tests.append(ir.lit("bool", ty.name == self.ctx.enums[n].rust, BOOL))
        if all(isinstance(t, ir.Lit) and t.kind == "bool" for t in tests):
            return ir.lit("bool", any(bool(t.value) for t in tests if isinstance(t, ir.Lit)), BOOL)
        out = tests[0]
        for t in tests[1:]:
            out = bin_("||", out, t, BOOL)
        return out

    def _arguments(self, node: ast.Call, entry: dict[str, str]) -> list[ast.expr]:
        """Positional argument nodes; `params = "s, safe='/'"` binds keywords and fills defaults."""
        params = entry.get("params")
        if params is None:
            if node.keywords:
                raise Unsupported("PY2RS019", "keyword arguments to a library_map function", node)
            return list(node.args)
        header = ast.parse(f"def _({params}): pass").body[0]  # parsed, never executed
        assert isinstance(header, ast.FunctionDef)
        names = [a.arg for a in header.args.args]
        defaults = dict(zip(reversed(names), reversed(header.args.defaults), strict=False))
        given = dict(zip(names, node.args, strict=False))
        for k in node.keywords:
            if k.arg not in names or k.arg in given:
                raise Unsupported("PY2RS019", f"unsupported keyword argument {k.arg}=", node)
            given[k.arg] = k.value
        if len(node.args) > len(names) or any(n not in given and n not in defaults for n in names):
            raise Unsupported("PY2RS019", "unexpected argument count", node)
        out = [given.get(n, defaults.get(n)) for n in names]
        return [ast.copy_location(a, node) if not hasattr(a, "lineno") else a for a in out if a]

    def _library(self, node: ast.Call, entry: dict[str, str]) -> ir.RExpr:
        args = [self.expr(a) for a in self._arguments(node, entry)]
        if entry.get("coerce") == "value":  # e.g. json.dumps(x): any serialisable value
            args = [self.coerce(a, VALUE) for a in args]
        elif entry.get("coerce") == "bytes":  # str arguments are accepted and encoded
            args = [self._as_bytes(a) for a in args]
        feature = entry.get("feature")
        if feature:
            if self.ctx.cfg.vendor_runtime:
                raise Unsupported(
                    "PY2RS010",
                    f"{ast.unparse(node.func)} needs the python2rust-rt feature {feature}, "
                    "which vendor_runtime cannot provide",
                    node,
                )
            self.ctx.features.add(feature)
        self.ctx.templates += 1
        ty = self.ctx.library_type(entry)
        call = ir.Template(template=entry["rust"], args=args, ty=ty)
        kind = entry.get("raises")
        if kind is None:
            return call
        if ty.name == "Future":
            inner = arg(ty)
            if self.catches(kind):
                return ir.Template(
                    template=entry["rust"],
                    args=args,
                    ty=T("Future", inner, T("rt::PyError")),
                )
            self.drift("PY2RS045", node, f"{kind} becomes a panic outside a try")
            return ir.Template(
                template=f"async {{ rt::or_panic(({entry['rust']}).await) }}",
                args=args,
                ty=ty,
            )
        if self.catches(kind):  # the template returns a Result: propagate it into the try
            return self.question(call, ty, node)
        self.drift("PY2RS045", node, f"{kind} becomes a panic outside a try")
        return ir.rt("or_panic", call, ty=ty)

    def _as_bytes(self, e: ir.RExpr) -> ir.RExpr:
        if peel(e.ty) == STR:
            return ir.method(ir.method(e, "as_bytes"), "to_vec", ty=BYTES)
        return e

    def _log(self, node: ast.Call, method: str) -> ir.RExpr:
        """`logger.info("x %s", a, key=v)` -> `tracing::info!("x {} key={}", a, v)`."""
        level = LOG_LEVELS.get(method)
        if level is None or not node.args:
            raise Unsupported("PY2RS019", f"logger.{method}()", node)
        msg, rest = node.args[0], node.args[1:]
        if isinstance(msg, ast.Constant) and isinstance(msg.value, str):
            parts = PERCENT.split(msg.value)
            marks = PERCENT.findall(msg.value)
            if any(m not in ("%%", "%s", "%d", "%i", "%f", "%r") for m in marks) or len(
                rest
            ) != sum(m != "%%" for m in marks):
                raise Unsupported("PY2RS019", "logging call with unsupported %-formatting", node)
            template = ""
            for i, text in enumerate(parts):
                template += text.replace("{", "{{").replace("}", "}}")
                if i < len(marks):
                    template += "%" if marks[i] == "%%" else "{}"
            shown = [fstrings.display(self, self.expr(a), node) for a in rest]
        else:
            if rest:
                raise Unsupported(
                    "PY2RS019", "logging call with arguments after a computed message", node
                )
            template, shown = "{}", [fstrings.display(self, self.expr(msg), node)]
        for k in node.keywords:
            if k.arg is None:
                raise Unsupported("PY2RS019", "unsupported logging keyword", node)
            if k.arg in ("stacklevel", "stack_info"):
                continue
            if k.arg == "exc_info":
                if isinstance(k.value, ast.Constant) and isinstance(k.value.value, bool):
                    continue
                template += " exc_info={}"
                shown.append(fstrings.display(self, self.expr(k.value), node))
                continue
            if k.arg == "extra":
                if isinstance(k.value, ast.Dict) and all(
                    isinstance(dk, ast.Constant) and isinstance(dk.value, str)
                    for dk in k.value.keys
                ):
                    for dk, dv in zip(k.value.keys, k.value.values, strict=True):
                        assert isinstance(dk, ast.Constant) and isinstance(dk.value, str)
                        key_esc = dk.value.replace("{", "{{").replace("}", "}}")
                        template += f" {key_esc}={{}}"
                        shown.append(fstrings.display(self, self.expr(dv), node))
                    continue
                template += " extra={}"
                shown.append(fstrings.display(self, self.expr(k.value), node))
                continue
            template += f" {k.arg}={{}}"
            shown.append(fstrings.display(self, self.expr(k.value), node))
        return ir.Macro(name=f"tracing::{level}", args=shown, template=template, ty=UNIT)

    def _call_local(self, node: ast.Call, sig: FuncSig) -> ir.RExpr:
        bound = self._bind(node, sig)
        call = ir.Call(
            func=ir.Path(path=sig.rust),
            args=[self._pass(p, bound[p.name]) for p in sig.params],
            ty=sig.ret,
        )
        if sig.is_async:  # a coroutine: awaiting it (expr_Await) unwraps the value and the Result
            err = (T("rt::PyError"),) if sig.fallible else ()
            call.ty = T("Future", sig.ret, *err)
            return call
        return self.question(call, sig.ret, node) if sig.fallible else call

    def _bind(self, node: ast.Call, sig: FuncSig) -> dict[str, ir.RExpr]:
        plain = [p for p in sig.params if p.kind in ("pos", "kwonly")]
        vararg = next((p for p in sig.params if p.kind == "vararg"), None)
        kwarg = next((p for p in sig.params if p.kind == "kwarg"), None)
        positional = [p for p in plain if p.kind == "pos"]
        values = [self.expr(a) for a in node.args]
        bound: dict[str, ir.RExpr] = {p.name: v for p, v in zip(positional, values, strict=False)}
        extras = values[len(positional) :]
        if extras and not vararg:
            raise Unsupported("PY2RS019", f"too many arguments to {sig.name}()", node)
        extra_kw: list[tuple[str, ir.RExpr]] = []
        for k in node.keywords:
            if k.arg in {p.name for p in plain} and k.arg not in bound:
                bound[k.arg] = self.expr(k.value)
            elif kwarg and k.arg:
                extra_kw.append((k.arg, self.expr(k.value)))
            else:
                raise Unsupported("PY2RS019", f"unexpected or repeated keyword {k.arg}=", node)
        for p in plain:
            if p.name not in bound:
                if p.default is None:
                    raise Unsupported(
                        "PY2RS019", f"missing argument {p.name} in call to {sig.name}()", node
                    )
                bound[p.name] = self.expr(p.default)
        if vararg:
            items = [self.coerce(e, arg(vararg.ty)) for e in extras]
            bound[vararg.name] = (
                ir.Macro(name="vec", args=items, ty=vararg.ty)
                if items
                else ir.Call(func=ir.Path(path="Vec::new"), ty=vararg.ty)
            )
        if kwarg:
            pairs: list[ir.RExpr] = [
                ir.TupleX(elems=[lit_str(k), self.coerce(e, arg(kwarg.ty, 1))]) for k, e in extra_kw
            ]
            if pairs:
                bound[kwarg.name] = ir.Call(
                    func=ir.Path(path=f"{MAP}::from"), args=[ir.ArrayX(elems=pairs)], ty=kwarg.ty
                )
            else:
                bound[kwarg.name] = ir.Call(func=ir.Path(path=f"{MAP}::new"), ty=kwarg.ty)
        return bound

    def _pass(self, p: ParamSig, e: ir.RExpr) -> ir.RExpr:
        if p.conv == "&mut":
            return self.mut_ref(e)
        return self.coerce(e, p.ty)

    def _construct(self, node: ast.Call, model: ModelInfo) -> ir.RExpr:
        if model.init_sig is not None:
            bound = self._bind(node, model.init_sig)
            call = ir.Call(
                func=ir.Path(path=f"{model.rust}::new"),
                args=[self._pass(p, bound[p.name]) for p in model.init_sig.params],
                ty=T(model.rust),
            )
            return self.question(call, T(model.rust), node) if model.init_sig.fallible else call
        if model.unchecked or model.validated:  # Pydantic validates on construction too
            raise Unsupported(
                "PY2RS017",
                f"{model.rust}(..) would skip the model's validation: parse it instead",
                node,
            )
        fields = list(model.fields.values())
        if len(node.args) > len(fields):
            raise Unsupported("PY2RS019", f"too many arguments to {model.rust}()", node)
        given = {f.py_name: self.expr(a) for f, a in zip(fields, node.args, strict=False)}
        for k in node.keywords:
            if k.arg not in model.fields or k.arg in given:
                raise Unsupported("PY2RS019", f"unknown or repeated field {k.arg}", node)
            given[k.arg] = self.expr(k.value)
        parts: list[tuple[str, ir.RExpr]] = []
        for f in fields:
            if f.py_name in given:
                value = self.coerce(given[f.py_name], f.ty)
            elif f.default is not None:
                value = ir.dup(f.default)
            else:
                raise Unsupported(
                    "PY2RS019", f"missing required field {f.py_name} of {model.rust}", node
                )
            parts.append((f.rust, value))
        return ir.StructLit(name=model.rust, fields=parts, ty=T(model.rust))

    def _call_special_library(self, node: ast.Call, name: str) -> ir.RExpr | None:
        resolved = self.ctx.resolve(name)
        if resolved == "urllib.parse.parse_qs":
            kw = KwBag(node)
            args = [self.expr(a) for a in node.args]
            kw.finish(node)
            (qs,) = self._argc(node, args, 1)
            if self.shared:
                val_ty = self.store_ty(T("Vec", STR))
                return ir.Template(
                    template="rt::parse_qs({0}.as_str()).into_iter().map(|(k, v)| (k, rt::Shared::new(v))).collect::<IndexMap<String, rt::Shared<Vec<String>>>>()",
                    args=[qs],
                    ty=T(MAP, STR, val_ty),
                )
            return ir.Template(
                template="rt::parse_qs({0}.as_str()).into_iter().collect::<IndexMap<String, Vec<String>>>()",
                args=[qs],
                ty=T(MAP, STR, T("Vec", STR)),
            )
        if resolved == "os.getenv":
            kw = KwBag(node)
            args = [self.expr(a) for a in node.args]
            default_kw = kw.get("default")
            if default_kw is not None:
                args.append(self.expr(default_kw))
            kw.finish(node)
            args = self._argc(node, args, 1, 2)
            base = ir.method(
                ir.Call(
                    func=ir.Path(path="std::env::var"),
                    args=[self.as_str(args[0])],
                ),
                "ok",
                ty=T("Option", STR),
            )
            if len(args) == 1 or is_none(args[1]):
                return base
            default = self.coerce(args[1], STR)
            if isinstance(default, ir.Lit) and default.kind == "str" and default.value == "":
                return ir.method(base, "unwrap_or_default", ty=STR)
            return ir.method(base, "unwrap_or", default, ty=STR)
        if resolved == "itertools.chain":
            if node.keywords or len(node.args) < 2:
                return None
            its = [self.as_iter(self.expr(a), node) for a in node.args]
            ety = arg(its[0].ty)
            out = its[0]
            for nxt in its[1:]:
                arg_it = (
                    nxt.recv
                    if isinstance(nxt, ir.Method) and nxt.name == "into_iter" and not nxt.args
                    else nxt
                )
                out = ir.method(out, "chain", arg_it, ty=T("Iter", ety))
            return out
        if resolved == "itertools.islice":
            if node.keywords or len(node.args) not in (2, 3):
                return None
            it = self.as_iter(self.expr(node.args[0]), node)
            ety = arg(it.ty)
            if len(node.args) == 2:
                stop = self.expr(node.args[1])
                stop_u = ir.Template(
                    template='usize::try_from({0}).expect("ValueError: islice argument must be >= 0")',
                    args=[stop],
                    ty=T("usize"),
                )
                return ir.method(it, "take", stop_u, ty=T("Iter", ety))
            start, stop = self.expr(node.args[1]), self.expr(node.args[2])
            start_u = ir.Template(
                template='usize::try_from({0}).expect("ValueError: islice argument must be >= 0")',
                args=[start],
                ty=T("usize"),
            )
            stop_u = ir.Template(
                template='usize::try_from({0}).expect("ValueError: islice argument must be >= 0")',
                args=[stop],
                ty=T("usize"),
            )
            skipped = ir.method(it, "skip", start_u, ty=T("Iter", ety))
            count = ir.method(stop_u, "saturating_sub", ir.dup(start_u), ty=T("usize"))
            return ir.method(skipped, "take", count, ty=T("Iter", ety))
        if resolved == "collections.Counter":
            if node.keywords or len(node.args) != 1:
                return None
            it = self.as_iter(self.expr(node.args[0]), node)
            ety = arg(it.ty)
            src_it = (
                it.recv
                if isinstance(it, ir.Method) and it.name == "into_iter" and not it.args
                else it
            )
            pairs = ir.rt("counter", src_it, ty=T("Vec", T("tuple", ety, INT)))
            return ir.method(
                ir.method(pairs, "into_iter"),
                "collect",
                ty=T(MAP, ety, INT),
                turbofish=T(MAP, ety, INT),
            )
        if resolved == "datetime.timedelta":
            kw = KwBag(node)
            pos = [self.expr(a) for a in node.args]
            # Positional order in Python: (days=0, seconds=0, microseconds=0, milliseconds=0, minutes=0, hours=0, weeks=0)
            names = ("days", "seconds", "microseconds", "milliseconds", "minutes", "hours", "weeks")
            vals: dict[str, ir.RExpr] = dict(zip(names, pos, strict=False))
            for k in names:
                if (v := kw.get(k)) is not None:
                    vals[k] = self.expr(v)
            kw.finish(node)
            if not vals:
                return ir.Call(
                    func=ir.Path(path="chrono::Duration::zero"),
                    args=[],
                    ty=T("chrono::Duration"),
                )
            parts: list[ir.RExpr] = []
            scale = {
                "weeks": 7 * 86400 * 1000,
                "days": 86400 * 1000,
                "hours": 3600 * 1000,
                "minutes": 60 * 1000,
                "seconds": 1000,
                "milliseconds": 1,
            }
            for k, mult in scale.items():
                if k in vals:
                    v = vals[k]
                    if peel(v.ty) == INT:
                        parts.append(v if mult == 1 else bin_("*", v, int_lit(mult), INT))
                    elif peel(v.ty) == FLOAT:
                        parts.append(
                            ir.Cast(
                                operand=bin_("*", v, ir.lit("float", float(mult), FLOAT), FLOAT),
                                ty=INT,
                            )
                        )
                    else:
                        return None
            if "microseconds" in vals:
                return None
            total = parts[0]
            for p_expr in parts[1:]:
                total = bin_("+", total, p_expr, INT)
            return ir.Call(
                func=ir.Path(path="chrono::Duration::milliseconds"),
                args=[total],
                ty=T("chrono::Duration"),
            )
        if resolved == "functools.reduce":
            if node.keywords or len(node.args) not in (2, 3):
                return None
            fn_node = node.args[0]
            it = self.as_iter(self.expr(node.args[1]), node)
            ety = arg(it.ty)
            if not isinstance(fn_node, ast.Lambda):
                return None
            if len(node.args) == 3:
                init = self.expr(node.args[2])
                acc_ty = peel(init.ty)
                fn_expr = self.expr_Lambda(fn_node, [acc_ty, ety])
                return ir.method(it, "fold", init, fn_expr, ty=acc_ty)
            fn_expr = self.expr_Lambda(fn_node, [ety, ety])
            self.drift("PY2RS045", node, "functools.reduce() of an empty sequence panics")
            return expect(
                ir.method(it, "reduce", fn_expr, ty=T("Option", ety)), "empty sequence", ety
            )
        if resolved == "asyncio.sleep" and len(node.args) == 1 and not node.keywords:
            secs = self.coerce(self.expr(node.args[0]), FLOAT, promote=True)
            self.ctx.templates += 1
            return ir.Template(
                template="tokio::time::sleep(std::time::Duration::from_secs_f64({0}))",
                args=[secs],
                ty=T("Future", UNIT),
            )
        if resolved == "asyncio.Semaphore" and len(node.args) <= 1 and not node.keywords:
            n_e = self.expr(node.args[0]) if node.args else ir.lit("int", 1, T("usize"), None)
            lit_n = ir.lit_int(n_e)
            if lit_n is not None and lit_n >= 0:
                permits = ir.lit("int", lit_n, T("usize"), None)
                tpl = "std::sync::Arc::new(tokio::sync::Semaphore::new({0}))"
            else:
                permits = n_e
                tpl = "std::sync::Arc::new(tokio::sync::Semaphore::new({0} as usize))"
            self.ctx.templates += 1
            return ir.Template(
                template=tpl, args=[permits], ty=T("std::sync::Arc<tokio::sync::Semaphore>")
            )
        if resolved == "asyncio.gather":
            return self._lower_asyncio_gather(node)
        if resolved == "asyncio.wait_for":
            return self._lower_asyncio_wait_for(node)
        if resolved == "asyncio.create_task":
            return self._lower_asyncio_create_task(node)
        if resolved == "asyncio.to_thread":
            return self._lower_asyncio_to_thread(node)
        if resolved in (
            "psycopg.connect",
            "psycopg2.connect",
            "psycopg.AsyncConnection.connect",
            "psycopg_pool.AsyncConnectionPool",
            "psycopg_pool.ConnectionPool",
        ):
            dsn: ast.expr | None = node.args[0] if node.args else None
            for k in node.keywords:
                if k.arg in ("conninfo", "dsn") and dsn is None:
                    dsn = k.value
            if dsn is None:
                return None
            dsn_e = self.expr(dsn)
            self.ctx.templates += 1
            if resolved == "psycopg.AsyncConnection.connect":
                tpl = "<sqlx::PgConnection as sqlx::Connection>::connect({0}.as_str()).await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))"
                return self._async_db_result(
                    node, tpl, [dsn_e], T("sqlx::PgConnection"), f"{resolved}()"
                )
            if resolved in ("psycopg_pool.AsyncConnectionPool", "psycopg_pool.ConnectionPool"):
                call = ir.Template(
                    template="sqlx::PgPool::connect_lazy({0}.as_str()).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
                    args=[dsn_e],
                    ty=T("sqlx::PgPool"),
                )
                return self._db_result(node, call, T("sqlx::PgPool"), f"{resolved}()")
            call = ir.Template(
                template="postgres::Client::connect({0}.as_str(), postgres::NoTls).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
                args=[dsn_e],
                ty=T("postgres::Client"),
            )
            return self._db_result(node, call, T("postgres::Client"), f"{resolved}()")
        if resolved in ("httpx.AsyncClient", "aiohttp.ClientSession"):
            self.ctx.templates += 1
            return ir.Template(template="reqwest::Client::new()", args=[], ty=T("reqwest::Client"))
        if resolved in ("httpx.Client", "requests.Session"):
            self.ctx.templates += 1
            return ir.Template(
                template="reqwest::blocking::Client::new()",
                args=[],
                ty=T("reqwest::blocking::Client"),
            )
        if resolved in ("duckdb.connect", "sqlite3.connect"):
            kw = KwBag(node)
            args = [self.expr(a) for a in node.args]
            db_kw = kw.get("database")
            if db_kw is not None:
                args.append(self.expr(db_kw))
            kw.finish(node)
            crate = "duckdb" if resolved == "duckdb.connect" else "rusqlite"
            ty = T(f"{crate}::Connection")
            if not args or (
                len(args) == 1
                and isinstance(args[0], ir.Lit)
                and args[0].kind == "str"
                and args[0].value == ":memory:"
            ):
                call: ir.RExpr = ir.Template(
                    template=f"{crate}::Connection::open_in_memory().map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
                    args=[],
                    ty=ty,
                )
            elif len(args) == 1:
                call = ir.Template(
                    template=f"{crate}::Connection::open({{0}}.as_str()).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
                    args=[args[0]],
                    ty=ty,
                )
            else:
                return None
            self.ctx.templates += 1
            if self.catches("RuntimeError"):
                return self.question(call, ty, node)
            self.drift("PY2RS045", node, f"{resolved}() panics on error outside a try")
            return ir.rt("or_panic", call, ty=ty)
        return None

    # -- attribute calls ------------------------------------------------------------------
    def _call_attr(self, node: ast.Call, f: ast.Attribute) -> ir.RExpr:
        name = dotted(f)
        if name and not self.lookup(name.split(".")[0]):
            special = self._call_special_library(node, name)
            if special is not None:
                return special
            entry = self.ctx.library_entry(name)
            if entry:
                return self._library(node, entry)
        member = (
            self.ctx.project_member(name) if name and not self.lookup(name.split(".")[0]) else None
        )
        if member is not None:
            return self._call_member(node, *member)
        if (
            isinstance(f.value, ast.Name)
            and f.value.id in self.ctx.loggers
            and not self.lookup(f.value.id)
        ):
            return self._log(node, f.attr)
        if isinstance(f.value, ast.Name) and f.value.id in self.cursors:
            return self._call_cursor(node, f.value.id, f.attr)
        if isinstance(f.value, ast.Name) and not self.lookup(f.value.id):
            cls_model = self.ctx.models.get(f.value.id)
            if cls_model is not None:
                sm = cls_model.methods.get(f.attr)
                if sm is not None and sm.is_static:
                    return self._call_local(
                        node, dataclasses.replace(sm.sig, rust=f"{cls_model.rust}::{sm.rust}")
                    )
        recv = self.expr(f.value)
        recv_ty = peel(recv.ty)
        if recv_ty.name == "Option":
            inner_model = self.ctx.model_by_rust(peel(arg(recv_ty)).name)
            if inner_model is not None and f.attr in inner_model.methods:
                self.drift(
                    "PY2RS045", node, f".{f.attr}() on an Option panics (AttributeError) when None"
                )
                message = f"AttributeError: 'NoneType' object has no attribute '{f.attr}'"
                recv = expect(ir.method(recv, "as_ref"), message, arg(recv_ty))
                recv_ty = peel(recv.ty)
        model = self.ctx.model_by_rust(recv_ty.name)
        if model is not None:
            m = model.methods.get(f.attr)
            if m is None:
                for tname in model.traits:
                    tinfo = self.ctx.traits.get(tname)
                    if tinfo is not None and f.attr in tinfo.methods:
                        m = tinfo.methods[f.attr]
                        break
            if m is not None:
                if m.is_static:
                    return self._call_local(
                        node, dataclasses.replace(m.sig, rust=f"{model.rust}::{m.rust}")
                    )
                bound = self._bind(node, m.sig)
                if m.sig.is_async and not m.mutates_self and isinstance(recv, ir.Borrow):
                    cloned = ir.CloneX(operand=recv, ty=recv.ty, span=recv.span)
                    method_recv: ir.RExpr = ir.BlockX(
                        stmts=[ir.Let(ir.PVar("recv"), None, cloned)],
                        tail=ir.Var(name="recv", ty=recv.ty),
                        ty=recv.ty,
                        span=recv.span,
                    )
                else:
                    method_recv = recv
                call = ir.method(
                    method_recv,
                    m.rust,
                    *[self._pass(p, bound[p.name]) for p in m.sig.params],
                    ty=m.sig.ret,
                    mut_recv=m.mutates_self,
                )
                if m.sig.is_async:
                    err = (T("rt::PyError"),) if m.sig.fallible else ()
                    call.ty = T("Future", m.sig.ret, *err)
                    return call
                return self.question(call, m.sig.ret, node) if m.sig.fallible else call
        if (tname := trait_name_of(recv_ty)) is not None:
            tinfo = self.ctx.trait_by_rust(tname)
            if tinfo is not None and f.attr in tinfo.methods:
                m = tinfo.methods[f.attr]
                bound = self._bind(node, m.sig)
                call = ir.method(
                    recv,
                    m.rust,
                    *[self._pass(p, bound[p.name]) for p in m.sig.params],
                    ty=m.sig.ret,
                    mut_recv=m.mutates_self,
                )
                return self.question(call, m.sig.ret, node) if m.sig.fallible else call
        if peel(recv.ty).name == "Option" and hasattr(
            self, f"m_{self._kind(peel(arg(recv.ty)))}_{f.attr}"
        ):
            self.drift(
                "PY2RS045", node, f".{f.attr}() on an Option panics (AttributeError) when None"
            )
            message = f"AttributeError: 'NoneType' object has no attribute '{f.attr}'"
            inner_ty = arg(recv.ty)
            recv = expect(ir.method(recv, "as_ref"), message, inner_ty)
            if inner_ty.name == SHARED:
                recv = ir.Borrow(operand=recv, ty=peel(inner_ty))
        handler = getattr(self, f"m_{self._kind(peel(recv.ty))}_{f.attr}", None)
        if handler is None:
            raise Unsupported(
                "PY2RS019", f"method .{f.attr}() on a value of type {peel(recv.ty).rust()}", node
            )
        kw = KwBag(node)
        result = handler(node, recv, [self.expr(a) for a in node.args], kw)
        kw.finish(node)
        return result

    @staticmethod
    def _kind(ty: RType) -> str:
        return "bytes" if ty == BYTES else KIND.get(ty.name, "none")

    def _call_member(self, node: ast.Call, sym: Symbol, prefix: str) -> ir.RExpr:
        """A call through an imported project module: `m.func(x)` -> `m::func(x)`."""
        if sym.kind == "func":
            return self._call_local(
                node, dataclasses.replace(sym.obj, rust=f"{prefix}::{sym.obj.rust}")
            )
        if sym.kind == "model":
            from ..frontend.project_imports import use_defaults

            use_defaults(self.ctx, sym)
            return self._construct(
                node, dataclasses.replace(sym.obj, rust=f"{prefix}::{sym.obj.rust}")
            )
        raise Unsupported("PY2RS019", f"call of {sym.module}.{sym.name} ({sym.kind})", node)

    def _argc(
        self, node: ast.Call, args: list[ir.RExpr], lo: int, hi: int | None = None
    ) -> list[ir.RExpr]:
        if not lo <= len(args) <= (lo if hi is None else hi):
            raise Unsupported(
                "PY2RS019", f"unexpected argument count in {ast.unparse(node.func)}()", node
            )
        return args

    def _refine(self, target: ast.expr, ty: RType) -> None:
        if isinstance(target, ast.Name):
            var = self.lookup(target.id)
            if var and not var.ty.known and var.ty.name != "&mut":
                var.ty = self.inner_ty(ty) if var.rust in self.plain else self.store_ty(ty)

    def _receiver(self, node: ast.Call) -> ast.expr:
        assert isinstance(node.func, ast.Attribute)
        return node.func.value

    def _flag(self, node: ast.expr | None) -> ir.RExpr:
        return self.cond(node) if node is not None else ir.lit("bool", False, BOOL)

    def _collect(self, e: ir.RExpr, ty: RType) -> ir.RExpr:
        return ir.method(e, "collect", ty=ty, turbofish=ty)

    # -- builtins -------------------------------------------------------------------------
    def b_len(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        (x,) = self._argc(node, args, 1)
        name = peel(x.ty).name
        if name == "String":
            count = ir.method(ir.method(x, "chars"), "count", ty=T("usize"))
        elif name == "Iter":
            count = ir.method(x, "count", ty=T("usize"))
        elif name == "serde_json::Value":
            return ir.rt("value_len", self.ref_of(x), ty=INT)
        elif name == "polars::prelude::DataFrame":
            count = ir.method(x, "height", ty=T("usize"))
        elif name in ("Vec", MAP, SET):
            count = ir.method(x, "len", ty=T("usize"))
        elif (model := self.ctx.model_by_rust(name)) is not None and "__len__" in model.methods:
            m = model.methods["__len__"]
            call = ir.method(x, m.rust, ty=m.sig.ret, mut_recv=m.mutates_self)
            return self.question(call, m.sig.ret, node) if m.sig.fallible else call
        else:
            raise Unsupported("PY2RS019", f"len() of {peel(x.ty).rust()}", node)
        return ir.Cast(operand=count, ty=INT)

    def b_range(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        v = self._argc(node, args, 1, 3)
        if any(peel(a.ty) != INT for a in v):
            raise Unsupported("PY2RS019", "range() with non-int arguments", node)
        step = ir.lit_int(v[2]) if len(v) == 3 else None
        it = T("Iter", INT)
        result: ir.RExpr
        if len(v) == 1:
            result = ir.RangeX(lo=int_lit(0), hi=v[0], ty=it)
        elif len(v) == 2:
            result = ir.RangeX(lo=v[0], hi=v[1], ty=it)
        elif step is None:  # a computed step: the runtime handles sign and zero
            result = ir.rt("range", *v, ty=it)
        elif step > 0:
            result = ir.method(ir.RangeX(lo=v[0], hi=v[1]), "step_by", v[2], ty=it)
        elif step < 0:
            lo = bin_("+", v[1], int_lit(1), INT)
            rev = ir.method(ir.RangeX(lo=lo, hi=v[0], inclusive=True), "rev")
            result = ir.method(rev, "step_by", int_lit(-step), ty=it)
        else:
            raise Unsupported("PY2RS019", "range() step must not be zero", node)
        if any(isinstance(part, ir.Borrow) for value in v for part in ir.walk(value)):
            return self._owned_iterator(result)
        return result

    def b_enumerate(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        args = self._argc(node, args, 1, 2)
        it = self.as_iter(args[0], node)
        start = kw.get("start")
        first = args[1] if len(args) == 2 else self.expr(start) if start else None
        i: ir.RExpr = ir.Cast(operand=ir.Var(name="i", ty=T("usize")), ty=INT)
        if first is not None and not (isinstance(first, ir.Lit) and first.value == 0):
            i = bin_("+", i, first, INT)
        x = ir.Var(name="x", ty=arg(it.ty))
        pair = ir.Closure(
            params=[ir.PTuple([ir.PVar("i"), ir.PVar("x")])], body=ir.TupleX(elems=[i, x])
        )
        ty = T("Iter", T("tuple", INT, arg(it.ty)))
        return ir.method(ir.method(it, "enumerate"), "map", pair, ty=ty)

    def b_zip(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        its = [self.as_iter(a, node) for a in self._argc(node, args, 2, 3)]
        ty = T("Iter", T("tuple", *(arg(i.ty) for i in its)))
        zipped = ir.method(its[0], "zip", its[1], ty=ty)
        if len(its) == 2:
            return zipped
        pat = ir.PTuple([ir.PTuple([ir.PVar("a"), ir.PVar("b")]), ir.PVar("c")])
        body = ir.TupleX(elems=[ir.Var(name=n) for n in "abc"])
        return ir.method(
            ir.method(zipped, "zip", its[2]), "map", ir.Closure(params=[pat], body=body), ty=ty
        )

    def b_reversed(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        it = self.as_iter(self._argc(node, args, 1)[0], node)
        return ir.method(it, "rev", ty=it.ty)

    def b_iter(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        return self.as_iter(self._argc(node, args, 1)[0], node)

    def b_next(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        args = self._argc(node, args, 1, 2)
        is_range = (
            isinstance(node.args[0], ast.Call)
            and isinstance(node.args[0].func, ast.Name)
            and node.args[0].func.id == "range"
        )
        if peel(args[0].ty).name != "Iter" or is_range:
            raise Unsupported(
                "PY2RS019", "next() requires an iterator (e.g. generator or iter())", node
            )
        ety = arg(args[0].ty)
        if isinstance(args[0], ir.Method) and args[0].name == "filter" and len(args[0].args) == 1:
            first = ir.method(args[0].recv, "find", args[0].args[0], ty=T("Option", ety))
        elif (
            isinstance(args[0], ir.Method)
            and args[0].name == "filter_map"
            and len(args[0].args) == 1
        ):
            first = ir.method(args[0].recv, "find_map", args[0].args[0], ty=T("Option", ety))
        else:
            first = ir.method(args[0], "next", ty=T("Option", ety))
        if len(args) == 2:
            if is_none(args[1]):
                return ir.method(first, "flatten", ty=ety) if ety.name == "Option" else first
            default = self.coerce(args[1], ety)
            if isinstance(default, ir.Lit) and (
                (default.kind == "str" and default.value == "")
                or (default.kind == "int" and default.value == 0)
                or (default.kind == "float" and default.value == 0.0)
                or (default.kind == "bool" and default.value is False)
            ):
                return ir.method(first, "unwrap_or_default", ty=ety)
            if isinstance(default, (ir.Lit, ir.Var, ir.Path)):
                return ir.method(first, "unwrap_or", default, ty=ety)
            return ir.method(first, "unwrap_or_else", ir.Closure(params=[], body=default), ty=ety)
        if self.catches("StopIteration"):
            err = ir.Call(
                func=ir.Path(path="rt::PyError::new"),
                args=[ir.Path(path="&rt::kinds::STOP_ITERATION"), lit_str("")],
            )
            return self.question(
                ir.method(first, "ok_or_else", ir.Closure(params=[], body=err)), ety, node
            )
        self.drift("PY2RS045", node, "next() on an empty iterator panics")
        return expect(first, "StopIteration", ety)

    def b_sorted(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        it = self.as_iter(self._argc(node, args, 1)[0], node)
        key, rev = kw.get("key"), self._flag(kw.get("reverse"))
        self.drift("PY2RS047", node, "sorted() uses partial_cmp")
        ty = T("Vec", arg(it.ty))
        if key is None:
            return ir.rt("sorted", it, rev, ty=ty)
        if not isinstance(key, ast.Lambda):
            raise Unsupported("PY2RS019", "sorted(key=...) needs a lambda", node)
        return ir.rt("sorted_by_key", it, self.expr_Lambda(key, [arg(it.ty)]), rev, ty=ty)

    def _minmax(self, which: str, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        if kw.get("key") is not None:
            raise Unsupported("PY2RS019", f"{which}(key=...)", node)
        self.drift("PY2RS047", node, f"{which}() uses partial_cmp")
        default = kw.get("default")
        if len(args) > 1:
            common = ir.UNKNOWN
            for a in args:
                common = unify(common, peel(a.ty))
            return ir.rt(
                which,
                ir.ArrayX(elems=[self.coerce(a, common) for a in args]),
                ty=common if common.known else peel(args[0].ty),
            )
        it = self.as_iter(self._argc(node, args, 1)[0], node)
        if default is not None:
            d = self.coerce(self.expr(default), arg(it.ty))
            return ir.method(ir.rt(f"{which}_opt", it), "unwrap_or", d, ty=arg(it.ty))
        self.drift("PY2RS045", node, f"{which}() of an empty sequence panics")
        return ir.rt(which, it, ty=arg(it.ty))

    def b_min(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        return self._minmax("min", node, args, kw)

    def b_max(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        return self._minmax("max", node, args, kw)

    def b_sum(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        it = (
            self.as_iter(args[0], node)
            if args
            else self.as_iter(self.expr(kw.items["iterable"]), node)
        )
        ty = arg(it.ty)
        if ty not in (INT, FLOAT):
            raise Unsupported("PY2RS019", f"sum() over {ty.rust()}", node)
        if ty == INT:
            self.drift("PY2RS041", node, "sum() over ints")
        if ty == FLOAT:
            self.drift("PY2RS042", node, "sum(floats) uses compensated summation like CPython")
            start = (
                self.coerce(args[1], FLOAT, promote=True)
                if len(args) > 1
                else ir.lit("float", 0.0, FLOAT)
            )
            src_it = (
                it.recv
                if isinstance(it, ir.Method) and it.name == "into_iter" and not it.args
                else it
            )
            return ir.rt("sum_f64", src_it, start, ty=FLOAT)
        if self.ctx.cfg.int_overflow == "checked":
            src_it = (
                it.recv
                if isinstance(it, ir.Method) and it.name == "into_iter" and not it.args
                else it
            )
            total: ir.RExpr = ir.rt("sum", src_it, ty=INT)
        else:
            total = ir.method(it, "sum", ty=ty, turbofish=ty)
        return bin_("+", total, args[1], ty) if len(args) > 1 else total

    def _quantifier(self, which: str, node: ast.Call, args: list[ir.RExpr]) -> ir.RExpr:
        it = self.as_iter(self._argc(node, args, 1)[0], node)
        ety = arg(it.ty)
        b = ir.Var(name="b", ty=ety)
        test = b if ety == BOOL else self.truthy(b, node)
        return ir.method(it, which, closure(["b"], test), ty=BOOL)

    def b_any(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        return self._quantifier("any", node, args)

    def b_all(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        return self._quantifier("all", node, args)

    def b_abs(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        x = self._argc(node, args, 1)[0]
        if peel(x.ty) not in (INT, FLOAT):
            raise Unsupported("PY2RS019", f"abs() of {peel(x.ty).rust()}", node)
        mode = self.ctx.cfg.int_overflow
        if peel(x.ty) == INT and mode == "checked":
            return ir.rt("abs", x, ty=INT)
        return ir.method(
            x, "wrapping_abs" if peel(x.ty) == INT and mode == "wrapping" else "abs", ty=peel(x.ty)
        )

    def b_round(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        args = self._argc(node, args, 1, 2)
        digits_node = kw.get("ndigits")
        digits = args[1] if len(args) == 2 else self.expr(digits_node) if digits_node else None
        if digits is not None:
            if (
                peel(args[0].ty) != FLOAT
                or (ir.lit_int(digits) or 0) < 0
                or ir.lit_int(digits) is None
            ):
                raise Unsupported(
                    "PY2RS019", "round(x, n) needs a float and a literal n >= 0", node
                )
            self.drift("PY2RS042", node, "round(x, n)")
            return ir.rt("round_digits", args[0], digits, ty=FLOAT)
        x = self.coerce(args[0], FLOAT, promote=True)
        self.drift("PY2RS045", node, "round() of nan/inf or beyond i64 panics")
        return ir.rt("round", x, ty=INT)

    def b_Decimal(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        """A Decimal literal as its String (JSON) form; arithmetic on it is not translated."""
        (x,) = self._argc(node, args, 1)
        if isinstance(x, ir.Lit) and x.kind in ("int", "str"):
            return lit_str(str(x.value))
        raise Unsupported("PY2RS019", "Decimal() of a computed value", node)

    def b_int(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        x = self._argc(node, args, 1)[0]
        ty = peel(x.ty)
        if ty == STR and self.catches("ValueError"):
            return self.question(ir.rt("try_int", self.as_str(x)), INT, node)
        if ty == STR:
            self.drift("PY2RS045", node, "int(str) panics instead of raising ValueError")
            return ir.rt("or_panic", ir.rt("try_int", self.as_str(x)), ty=INT)
        if ty == FLOAT:
            self.drift("PY2RS045", node, "int(float) of NaN/inf/huge values panics")
            return ir.rt("float_to_int", x, ty=INT)
        if ty == BOOL:
            return ir.Cast(operand=x, ty=INT)
        if ty == INT:
            return x
        if ty == VALUE:
            self.ctx.templates += 1
            tpl = '{0}.as_i64().or_else(|| {0}.as_f64().map(|f| f as i64)).or_else(|| {0}.as_str().and_then(|s| s.parse::<i64>().ok())).ok_or_else(|| rt::PyError::new(&rt::kinds::VALUE_ERROR, "invalid int value"))'
            call = ir.Template(template=tpl, args=[x], ty=INT)
            if self.catches("ValueError"):
                return self.question(call, INT, node)
            self.drift("PY2RS045", node, "int(Value) panics instead of raising ValueError")
            return ir.rt("or_panic", call, ty=INT)
        raise Unsupported("PY2RS019", f"int() of {ty.rust()}", node)

    def b_float(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        x = self._argc(node, args, 1)[0]
        ty = peel(x.ty)
        if ty == STR and self.catches("ValueError"):
            return self.question(ir.rt("try_float", self.as_str(x)), FLOAT, node)
        if ty == STR:
            self.drift("PY2RS045", node, "float(str) panics instead of raising ValueError")
            return ir.rt("or_panic", ir.rt("try_float", self.as_str(x)), ty=FLOAT)
        if ty in (INT, FLOAT):
            return self.coerce(x, FLOAT, promote=True)
        if ty == VALUE:
            self.ctx.templates += 1
            tpl = '{0}.as_f64().or_else(|| {0}.as_str().and_then(|s| s.parse::<f64>().ok())).ok_or_else(|| rt::PyError::new(&rt::kinds::VALUE_ERROR, "invalid float value"))'
            call = ir.Template(template=tpl, args=[x], ty=FLOAT)
            if self.catches("ValueError"):
                return self.question(call, FLOAT, node)
            self.drift("PY2RS045", node, "float(Value) panics instead of raising ValueError")
            return ir.rt("or_panic", call, ty=FLOAT)
        raise Unsupported("PY2RS019", f"float() of {ty.rust()}", node)

    def b_str(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        x = self._argc(node, args, 1)[0]
        shown = fstrings.display(self, x, node)
        return shown if shown.ty == STR else ir.method(shown, "to_string", ty=STR)

    def b_bool(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        return self.truthy(self._argc(node, args, 1)[0], node)

    def b_repr(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        x = self._argc(node, args, 1)[0]
        if peel(x.ty) == STR:
            return ir.rt("repr_str", self.as_str(x), ty=STR)
        if peel(x.ty).name == "rt::PyError":  # `KeyError('k')`, `ValueError('bad value')`
            return ir.method(x, "repr", ty=STR)
        return self.b_str(node, args, kw)

    def b_list(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        if not args:
            return ir.Call(func=ir.Path(path="Vec::new"), ty=T("Vec", UNKNOWN))
        it = self.as_iter(self._argc(node, args, 1)[0], node)
        return self._collect(it, T("Vec", arg(it.ty)))

    b_tuple = b_list

    def b_set(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        if not args:
            return ir.Call(func=ir.Path(path=f"{SET}::new"), ty=T(SET, UNKNOWN))
        it = self.as_iter(self._argc(node, args, 1)[0], node)
        return self._collect(it, T(SET, arg(it.ty)))

    b_frozenset = b_set

    def b_dict(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        if not args:
            return ir.Call(func=ir.Path(path=f"{MAP}::new"), ty=T(MAP, UNKNOWN, UNKNOWN))
        it = self.as_iter(self._argc(node, args, 1)[0], node)
        pair = arg(it.ty)
        if pair.name != "tuple" or len(pair.args) != 2:
            raise Unsupported("PY2RS019", "dict() needs an iterable of pairs", node)
        return self._collect(it, T(MAP, *pair.args))

    def b_ord(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        x = self._argc(node, args, 1)[0]
        first = ir.method(ir.method(x, "chars"), "next")
        return ir.Cast(
            operand=expect(first, "TypeError: ord() expected a character", T("char")), ty=INT
        )

    def b_chr(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        x = ir.Cast(operand=self._argc(node, args, 1)[0], ty=T("u32"))
        ch = ir.Call(func=ir.Path(path="char::from_u32"), args=[x])
        return ir.method(
            expect(ch, "ValueError: chr() arg not in range", T("char")), "to_string", ty=STR
        )

    def b_print(self, node: ast.Call, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        if kw.items:
            raise Unsupported("PY2RS019", "print() with keyword arguments", node)
        shown = [fstrings.display(self, a, node) for a in args]
        return ir.Macro(name="println", args=shown, template=" ".join(["{}"] * len(shown)), ty=UNIT)

    # -- str methods ----------------------------------------------------------------------
    def m_str_rsplit(
        self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        args = self._argc(node, args, 1, 2)
        limit = kw.get("maxsplit")
        count = args[1] if len(args) == 2 else self.expr(limit) if limit is not None else None
        if count is None:
            return self.m_str_split(node, s, args, kw)
        return ir.rt("rsplit_n", self.as_str(s), self.as_str(args[0]), count, ty=T("Vec", STR))

    def m_str_splitlines(
        self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        self.drift("PY2RS044", node, "splitlines() splits on \\n and \\r\\n only")
        to_s = closure(["p"], ir.method(ir.Var(name="p"), "to_string", ty=STR))
        return self._collect(ir.method(ir.method(s, "lines"), "map", to_s), T("Vec", STR))

    def m_value_get(self, node: ast.Call, v: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        args = self._argc(node, args, 1, 2)
        found = ir.method(
            ir.method(v, "get", self.ref_of(args[0])), "cloned", ty=T("Option", VALUE)
        )
        if len(args) == 1 or (isinstance(args[1], ir.Lit) and args[1].kind == "none"):
            return found
        return ir.method(found, "unwrap_or", self.coerce(args[1], VALUE), ty=VALUE)

    def m_value_keys(
        self, node: ast.Call, v: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        self.ctx.templates += 1
        return ir.Template(
            template="{0}.as_object().map(|m| m.keys().cloned().collect::<Vec<String>>()).unwrap_or_default()",
            args=[v],
            ty=T("Vec", STR),
        )

    def m_value_values(
        self, node: ast.Call, v: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        self.ctx.templates += 1
        return ir.Template(
            template="{0}.as_object().map(|m| m.values().cloned().collect::<Vec<serde_json::Value>>()).unwrap_or_default()",
            args=[v],
            ty=T("Vec", VALUE),
        )

    def m_value_items(
        self, node: ast.Call, v: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        self.ctx.templates += 1
        return ir.Template(
            template="{0}.as_object().map(|m| m.iter().map(|(k, v)| (k.clone(), v.clone())).collect::<Vec<(String, serde_json::Value)>>()).unwrap_or_default()",
            args=[v],
            ty=T("Vec", T("tuple", STR, VALUE)),
        )

    def m_str_encode(
        self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        if args and not (
            isinstance(args[0], ir.Lit) and str(args[0].value).lower() in ("utf-8", "utf8")
        ):
            raise Unsupported("PY2RS019", "encode() with an encoding other than utf-8", node)
        return self._as_bytes(s)

    def m_bytes_decode(
        self, node: ast.Call, b: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        if args and not (
            isinstance(args[0], ir.Lit) and str(args[0].value).lower() in ("utf-8", "utf8")
        ):
            raise Unsupported("PY2RS019", "decode() with an encoding other than utf-8", node)
        self.drift("PY2RS045", node, "decode() of invalid UTF-8 panics instead of raising")
        text = ir.Call(func=ir.Path(path="String::from_utf8"), args=[b], ty=T("Result", STR))
        return expect(text, "UnicodeDecodeError: invalid utf-8", STR)

    def m_match_group(
        self, node: ast.Call, m: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self.drift("PY2RS045", node, "group(n) of a group that did not match panics (Python: None)")
        if not args:
            return ir.method(m, "group", int_lit(0), ty=STR)
        (g,) = self._argc(node, args, 1)
        if peel(g.ty) == STR:
            return ir.method(m, "named", self.as_str(g), ty=STR)
        return ir.method(m, "group", g, ty=STR)

    def m_match_groups(
        self, node: ast.Call, m: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        return ir.method(m, "groups", ty=T("Vec", STR))

    def m_match_start(
        self, node: ast.Call, m: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return ir.method(m, "start", ty=INT)

    def m_match_end(self, node: ast.Call, m: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        return ir.method(m, "end", ty=INT)

    def _pat_call(self, name: str, p: ir.RExpr, args: list[ir.RExpr], ty: RType) -> ir.RExpr:
        return ir.method(p, name, *[self.as_str(a) for a in args], ty=ty)

    def m_pattern_search(
        self, node: ast.Call, p: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return self._pat_call("search", p, self._argc(node, args, 1), option(T("rt::re::Match")))

    def m_pattern_match(
        self, node: ast.Call, p: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return self._pat_call("match_", p, self._argc(node, args, 1), option(T("rt::re::Match")))

    def m_pattern_fullmatch(
        self, node: ast.Call, p: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return self._pat_call("fullmatch", p, self._argc(node, args, 1), option(T("rt::re::Match")))

    def m_pattern_sub(
        self, node: ast.Call, p: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return self._pat_call("sub", p, self._argc(node, args, 2), STR)

    def m_pattern_findall(
        self, node: ast.Call, p: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return self._pat_call("findall", p, self._argc(node, args, 1), T("Vec", STR))

    def m_pattern_split(
        self, node: ast.Call, p: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return self._pat_call("split", p, self._argc(node, args, 1), T("Vec", STR))

    def m_digest_hexdigest(
        self, node: ast.Call, d: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return ir.method(d, "hexdigest", ty=STR)

    def m_digest_digest(
        self, node: ast.Call, d: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return ir.method(d, "digest", ty=BYTES)

    def m_str_split(self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        args = self._argc(node, args, 0, 2)
        limit = kw.get("maxsplit")
        sep = args[0] if args else None
        if len(args) == 2 or limit is not None:
            if sep is None:
                raise Unsupported("PY2RS019", "split(None, maxsplit)", node)
            n = args[1] if len(args) == 2 or limit is None else self.expr(limit)
            count = ir.Cast(operand=bin_("+", n, int_lit(1), INT), ty=T("usize"))
            head = ir.method(s, "splitn", count, self.ref_of(sep))
        elif sep is not None:
            head = ir.method(s, "split", self.ref_of(sep))
        else:
            return ir.rt("split_whitespace", self.as_str(s), ty=T("Vec", STR))
        to_s = closure(["p"], ir.method(ir.Var(name="p"), "to_string", ty=STR))
        return self._collect(ir.method(head, "map", to_s), T("Vec", STR))

    def _trim(self, name: str, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr]) -> ir.RExpr:
        args = self._argc(node, args, 0, 1)
        if not args:  # Python's whitespace, which includes U+001C..U+001F
            helper = {"trim": "strip", "trim_start": "lstrip", "trim_end": "rstrip"}[name]
            return ir.rt(helper, self.as_str(s), ty=STR)
        has = closure(["c"], ir.method(ir.dup(args[0]), "contains", ir.Var(name="c"), ty=BOOL))
        stripped = ir.method(s, f"{name}_matches", has)
        return ir.method(stripped, "to_string", ty=STR)

    def m_str_strip(self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        return self._trim("trim", node, s, args)

    def m_str_lstrip(
        self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return self._trim("trim_start", node, s, args)

    def m_str_rstrip(
        self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return self._trim("trim_end", node, s, args)

    def m_str_join(self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        (parts,) = self._argc(node, args, 1)
        if arg(parts.ty) != STR:
            raise Unsupported("PY2RS019", f"str.join over {peel(parts.ty).rust()}", node)
        if peel(parts.ty).name != "Vec":
            parts = self._collect(self.as_iter(parts, node), T("Vec", STR))
        return ir.method(parts, "join", self.as_str(s), ty=STR)

    def m_str_replace(
        self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        args = self._argc(node, args, 2, 3)
        old, new = self.ref_of(args[0]), self.as_str(args[1])
        if len(args) == 3:
            return ir.method(
                s, "replacen", old, new, ir.Cast(operand=args[2], ty=T("usize")), ty=STR
            )
        return ir.method(s, "replace", old, new, ty=STR)

    def _affix(self, rust: str, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr]) -> ir.RExpr:
        (x,) = self._argc(node, args, 1)
        if isinstance(x, ir.TupleX) and x.elems and all(peel(e.ty) == STR for e in x.elems):
            tests = [self._affix(rust, node, ir.dup(s), [e]) for e in x.elems]  # any of them
            out = tests[0]
            for t in tests[1:]:
                out = bin_("||", out, t, BOOL)
            return out
        if peel(x.ty) != STR:
            raise Unsupported("PY2RS019", f"{rust} with a {peel(x.ty).rust()} argument", node)
        return ir.method(s, rust, self.ref_of(x), ty=BOOL)

    def m_str_startswith(
        self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return self._affix("starts_with", node, s, args)

    def m_str_endswith(
        self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return self._affix("ends_with", node, s, args)

    def m_str_lower(self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        self.drift("PY2RS044", node, "lower()")
        return ir.method(s, "to_lowercase", ty=STR)

    def m_str_upper(self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        self.drift("PY2RS044", node, "upper()")
        return ir.method(s, "to_uppercase", ty=STR)

    def m_str_find(self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        (x,) = self._argc(node, args, 1)
        return ir.rt("str_find", self.as_str(s), self.as_str(x), ty=INT)

    def m_str_count(self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        (x,) = self._argc(node, args, 1)
        return ir.Cast(operand=ir.method(ir.method(s, "matches", self.ref_of(x)), "count"), ty=INT)

    def _predicate(self, test: str, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr]) -> ir.RExpr:
        self._argc(node, args, 0)
        self.drift("PY2RS044", node, f"str.{test}")
        each = closure(["c"], ir.method(ir.Var(name="c"), test, ty=BOOL))
        every = ir.method(ir.method(ir.dup(s), "chars"), "all", each, ty=BOOL)
        return bin_("&&", not_(ir.method(s, "is_empty", ty=BOOL)), every, BOOL)

    def m_str_isdigit(
        self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return self._predicate("is_ascii_digit", node, s, args)

    def m_str_isalpha(
        self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return self._predicate("is_alphabetic", node, s, args)

    def m_str_isalnum(
        self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return self._predicate("is_alphanumeric", node, s, args)

    def m_str_isspace(
        self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return self._predicate("is_whitespace", node, s, args)

    def _unaffix(self, rust: str, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr]) -> ir.RExpr:
        (x,) = self._argc(node, args, 1)
        stripped = ir.method(self.as_str(s), rust, self.ref_of(x))
        return ir.method(
            ir.method(stripped, "unwrap_or", self.as_str(ir.dup(s))), "to_string", ty=STR
        )

    def m_str_removeprefix(
        self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return self._unaffix("strip_prefix", node, s, args)

    def m_str_removesuffix(
        self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return self._unaffix("strip_suffix", node, s, args)

    # -- list methods ---------------------------------------------------------------------
    def m_list_append(
        self, node: ast.Call, xs: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        (x,) = self._argc(node, args, 1)
        item = self.coerce(x, arg(xs.ty))
        self._refine(self._receiver(node), T("Vec", peel(item.ty)))
        return ir.method(xs, "push", item, ty=UNIT)

    def m_list_insert(
        self, node: ast.Call, xs: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        i, x = self._argc(node, args, 2)
        item = self.coerce(x, arg(xs.ty))
        self._refine(self._receiver(node), T("Vec", peel(item.ty)))
        size = ir.method(ir.dup(xs), "len", ty=T("usize"))
        at = ir.rt("insert_at", self.coerce(i, INT), size, ty=T("usize"))
        return ir.method(xs, "insert", at, item, ty=UNIT)

    def m_list_extend(
        self, node: ast.Call, xs: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        (it,) = self._argc(node, args, 1)
        if isinstance(xs, ir.Var) and isinstance(it, ir.Var) and xs.name == it.name:
            return ir.method(xs, "extend_from_within", ir.Path(path=".."), ty=UNIT)
        items = self.as_iter(it, node)
        self._refine(self._receiver(node), T("Vec", arg(items.ty)))
        return ir.method(xs, "extend", items, ty=UNIT)

    def m_list_pop(self, node: ast.Call, xs: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        args = self._argc(node, args, 0, 1)
        self.drift("PY2RS045", node, "pop() panics instead of raising IndexError")
        if not args:
            return expect(ir.method(xs, "pop"), "IndexError: pop from empty list", arg(xs.ty))
        pos = ir.rt("idx", args[0], ir.method(ir.dup(xs), "len", ty=T("usize")), ty=T("usize"))
        return ir.method(xs, "remove", pos, ty=arg(xs.ty))

    def m_list_sort(
        self, node: ast.Call, xs: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        key, rev = kw.get("key"), self._flag(kw.get("reverse"))
        self.drift("PY2RS047", node, "sort() uses partial_cmp")
        if key is None:
            return ir.rt("sort", self.mut_ref(xs), rev, ty=UNIT)
        if not isinstance(key, ast.Lambda):
            raise Unsupported("PY2RS019", "sort(key=...) needs a lambda", node)
        return ir.rt(
            "sort_by_key", self.mut_ref(xs), self.expr_Lambda(key, [arg(xs.ty)]), rev, ty=UNIT
        )

    def m_list_reverse(
        self, node: ast.Call, xs: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return ir.method(xs, "reverse", ty=UNIT)

    def m_list_clear(
        self, node: ast.Call, xs: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return ir.method(xs, "clear", ty=UNIT)

    def m_list_copy(
        self, node: ast.Call, xs: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return self._clone_container(xs)

    def _clone_container(self, x: ir.RExpr) -> ir.RExpr:
        """A new container with the same elements (handles are shared, like Python's copy())."""
        return ir.method(x, "clone", ty=peel(x.ty)) if self.shared else x

    # -- dict methods ---------------------------------------------------------------------
    def m_dict_get(self, node: ast.Call, d: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        args = self._argc(node, args, 1, 2)
        v = arg(d.ty, 1)
        found = ir.method(ir.method(d, "get", self.ref_of(args[0])), "cloned", ty=T("Option", v))
        if len(args) == 1 or (isinstance(args[1], ir.Lit) and args[1].kind == "none"):
            if v.name == "Option":  # a stored None and a missing key are both None
                return ir.method(found, "flatten", ty=v)
            return found
        return ir.method(found, "unwrap_or", self.coerce(args[1], v), ty=v)

    def m_dict_setdefault(
        self, node: ast.Call, d: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        k, v = self._argc(node, args, 2)
        entry = ir.method(d, "entry", self.coerce(k, arg(d.ty, 0)))
        return ir.method(
            ir.method(entry, "or_insert", self.coerce(v, arg(d.ty, 1))), "clone", ty=arg(d.ty, 1)
        )

    def m_dict_pop(self, node: ast.Call, d: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        args = self._argc(node, args, 1, 2)
        taken = ir.method(d, "shift_remove", self.ref_of(args[0]))
        if len(args) == 1:
            self.drift("PY2RS045", node, "pop() panics instead of raising KeyError")
            return expect(taken, "KeyError", arg(d.ty, 1))
        return ir.method(taken, "unwrap_or", self.coerce(args[1], arg(d.ty, 1)), ty=arg(d.ty, 1))

    def m_dict_items(
        self, node: ast.Call, d: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        k, v = ir.Var(name="k"), ir.Var(name="v")
        body = ir.TupleX(elems=[ir.method(k, "clone"), ir.method(v, "clone")])
        pair = ir.Closure(params=[ir.PTuple([ir.PVar("k"), ir.PVar("v")])], body=body)
        item = T("Iter", T("tuple", *peel(d.ty).args))
        return self._snapshot(d, ir.method(ir.method(d, "iter"), "map", pair, ty=item), item)

    def m_dict_keys(self, node: ast.Call, d: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        item = T("Iter", arg(d.ty, 0))
        return self._snapshot(d, ir.method(ir.method(d, "keys"), "cloned", ty=item), item)

    def m_dict_values(
        self, node: ast.Call, d: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        item = T("Iter", arg(d.ty, 1))
        return self._snapshot(d, ir.method(ir.method(d, "values"), "cloned", ty=item), item)

    def m_dict_update(
        self, node: ast.Call, d: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        (other,) = self._argc(node, args, 1)
        return ir.method(d, "extend", self.m_dict_items(node, other, [], kw), ty=UNIT)

    def m_dict_clear(
        self, node: ast.Call, d: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return ir.method(d, "clear", ty=UNIT)

    def m_dict_copy(self, node: ast.Call, d: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        return self._clone_container(d)

    # -- set methods ----------------------------------------------------------------------
    def m_set_add(self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        (x,) = self._argc(node, args, 1)
        item = self.coerce(x, arg(s.ty))
        self._refine(self._receiver(node), T(SET, peel(item.ty)))
        return ir.method(s, "insert", item, ty=UNIT)

    def m_set_discard(
        self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        (x,) = self._argc(node, args, 1)
        remove = "shift_remove" if self.ctx.cfg.set_type == "indexset" else "remove"
        return ir.method(s, remove, self.ref_of(x), ty=UNIT)

    def m_set_update(
        self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        (it,) = self._argc(node, args, 1)
        return ir.method(s, "extend", self.as_iter(it, node), ty=UNIT)

    def m_set_clear(self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        return ir.method(s, "clear", ty=UNIT)

    def m_set_copy(self, node: ast.Call, s: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        return self._clone_container(s)

    # -- pathlib.Path methods -------------------------------------------------------------
    def m_path_exists(
        self, node: ast.Call, p: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        return ir.method(p, "exists", ty=BOOL)

    def m_path_is_file(
        self, node: ast.Call, p: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        return ir.method(p, "is_file", ty=BOOL)

    def m_path_is_dir(
        self, node: ast.Call, p: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        return ir.method(p, "is_dir", ty=BOOL)

    def m_path_read_text(
        self, node: ast.Call, p: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        kw.get("encoding")
        call = ir.rt("fs_read_text", self.ref_of(p), ty=STR)
        if self.catches("OSError"):
            return self.question(call, STR, node)
        return ir.rt("or_panic", call, ty=STR)

    def m_path_read_bytes(
        self, node: ast.Call, p: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        call = ir.rt("fs_read_bytes", self.ref_of(p), ty=BYTES)
        if self.catches("OSError"):
            return self.question(call, BYTES, node)
        return ir.rt("or_panic", call, ty=BYTES)

    def m_path_write_text(
        self, node: ast.Call, p: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        (text,) = self._argc(node, args, 1)
        kw.get("encoding")
        call = ir.rt("fs_write_text", self.ref_of(p), self.as_str(text), ty=INT)
        if self.catches("OSError"):
            return self.question(call, INT, node)
        return ir.rt("or_panic", call, ty=INT)

    def m_path_write_bytes(
        self, node: ast.Call, p: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        (data,) = self._argc(node, args, 1)
        call = ir.rt("fs_write_bytes", self.ref_of(p), ir.method(data, "as_slice"), ty=INT)
        if self.catches("OSError"):
            return self.question(call, INT, node)
        return ir.rt("or_panic", call, ty=INT)

    def m_path_mkdir(
        self, node: ast.Call, p: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        parents = self._flag(kw.get("parents"))
        exist_ok = self._flag(kw.get("exist_ok"))
        call = ir.rt("fs_makedirs", self.ref_of(p), parents, exist_ok, ty=UNIT)
        if self.catches("OSError"):
            return self.question(call, UNIT, node)
        return ir.rt("or_panic", call, ty=UNIT)

    def m_path_with_suffix(
        self, node: ast.Call, p: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        (suffix,) = self._argc(node, args, 1)
        trimmed = ir.method(
            suffix, "trim_start_matches", ir.Ref(operand=lit_str("."), elide=True), ty=STR
        )
        return ir.method(p, "with_extension", trimmed, ty=T("std::path::PathBuf"))

    def m_path_with_name(
        self, node: ast.Call, p: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        (name,) = self._argc(node, args, 1)
        return ir.method(p, "with_file_name", name, ty=T("std::path::PathBuf"))

    def m_path_joinpath(
        self, node: ast.Call, p: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        out = p
        for part in args:
            out = ir.method(out, "join", part, ty=T("std::path::PathBuf"))
        return out

    # -- urllib.parse.ParseResult methods -------------------------------------------------
    def m_parsedurl_geturl(
        self, node: ast.Call, u: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        return ir.method(u, "geturl", ty=STR)

    # -- datetime / date methods ----------------------------------------------------------
    def m_datetime_isoformat(
        self, node: ast.Call, dt: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        return ir.method(dt, "to_rfc3339", ty=STR)

    def m_datetime_timestamp(
        self, node: ast.Call, dt: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        return ir.Cast(operand=ir.method(dt, "timestamp", ty=INT), ty=FLOAT)

    def m_datetime_date(
        self, node: ast.Call, dt: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        return ir.method(dt, "date_naive", ty=T("chrono::NaiveDate"))

    def m_date_isoformat(
        self, node: ast.Call, d: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        return ir.method(d, "to_string", ty=STR)

    def m_timedelta_total_seconds(
        self, node: ast.Call, d: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        return bin_(
            "/",
            ir.Cast(operand=ir.method(d, "num_milliseconds", ty=INT), ty=FLOAT),
            ir.lit("float", 1000.0, FLOAT),
            FLOAT,
        )

    # -- httpx / requests Response methods ------------------------------------------------
    def m_httpresp_raise_for_status(
        self, node: ast.Call, r: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        return ir.Template(
            template="{0}.error_for_status().map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
            args=[r],
            ty=T("reqwest::Response"),
        )

    def m_httpresp_sync_raise_for_status(
        self, node: ast.Call, r: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        call = ir.Template(
            template="{0}.error_for_status().map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
            args=[r],
            ty=T("reqwest::blocking::Response"),
        )
        if self.catches("RuntimeError"):
            return self.question(call, T("reqwest::blocking::Response"), node)
        return ir.rt("or_panic", call, ty=T("reqwest::blocking::Response"))

    def m_httpresp_sync_text(
        self, node: ast.Call, r: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        call = ir.Template(
            template="{0}.text().map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
            args=[r],
            ty=STR,
        )
        if self.catches("RuntimeError"):
            return self.question(call, STR, node)
        return ir.rt("or_panic", call, ty=STR)

    def m_httpresp_sync_json(
        self, node: ast.Call, r: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        call = ir.Template(
            template="{0}.json::<serde_json::Value>().map_err(|e| rt::PyError::new(&rt::kinds::JSON_DECODE_ERROR, e.to_string()))",
            args=[r],
            ty=VALUE,
        )
        if self.catches("JSONDecodeError"):
            return self.question(call, VALUE, node)
        return ir.rt("or_panic", call, ty=VALUE)

    # -- pandas.DataFrame -> polars::prelude::DataFrame methods ---------------------------
    def m_df_head(self, node: ast.Call, df: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        args = self._argc(node, args, 0, 1)
        n = args[0] if args else int_lit(5)
        return ir.Template(
            template="{0}.head(Some({1} as usize))",
            args=[df, n],
            ty=T("polars::prelude::DataFrame"),
        )

    def m_df_tail(self, node: ast.Call, df: ir.RExpr, args: list[ir.RExpr], kw: KwBag) -> ir.RExpr:
        args = self._argc(node, args, 0, 1)
        n = args[0] if args else int_lit(5)
        return ir.Template(
            template="{0}.tail(Some({1} as usize))",
            args=[df, n],
            ty=T("polars::prelude::DataFrame"),
        )

    def m_df_dropna(
        self, node: ast.Call, df: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        call = ir.Template(
            template="{0}.drop_nulls::<String>(None).map_err(|e| rt::PyError::new(&rt::kinds::VALUE_ERROR, e.to_string()))",
            args=[df],
            ty=T("polars::prelude::DataFrame"),
        )
        if self.catches("ValueError"):
            return self.question(call, T("polars::prelude::DataFrame"), node)
        return ir.rt("or_panic", call, ty=T("polars::prelude::DataFrame"))

    # -- DuckDB -> duckdb::Connection methods ---------------------------------------------
    def _db_result(self, node: ast.Call, call: ir.RExpr, ty: RType, what: str) -> ir.RExpr:
        self.ctx.templates += 1
        if self.catches("RuntimeError"):
            return self.question(call, ty, node)
        self.drift("PY2RS045", node, f"{what} panics on error outside a try")
        return ir.rt("or_panic", call, ty=ty)

    def m_duckdb_execute(
        self, node: ast.Call, conn: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        (sql,) = self._argc(node, args, 1)
        call = ir.Template(
            template="{0}.execute_batch({1}.as_str()).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
            args=[conn, sql],
            ty=UNIT,
        )
        return self._db_result(node, call, UNIT, "duckdb.execute()")

    def m_duckdb_commit(
        self, node: ast.Call, conn: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        call = ir.Template(
            template='{0}.execute_batch("COMMIT").map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))',
            args=[conn],
            ty=UNIT,
        )
        return self._db_result(node, call, UNIT, "duckdb.commit()")

    def m_duckdb_rollback(
        self, node: ast.Call, conn: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        call = ir.Template(
            template='{0}.execute_batch("ROLLBACK").map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))',
            args=[conn],
            ty=UNIT,
        )
        return self._db_result(node, call, UNIT, "duckdb.rollback()")

    def m_duckdb_close(
        self, node: ast.Call, conn: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        return ir.Lit(kind="unit")

    # -- SQLite -> rusqlite::Connection methods -------------------------------------------
    def m_sqlite_execute(
        self, node: ast.Call, conn: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        (sql,) = self._argc(node, args, 1)
        call = ir.Template(
            template="{0}.execute({1}.as_str(), []).map(|n| n as i64).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
            args=[conn, sql],
            ty=INT,
        )
        return self._db_result(node, call, INT, "sqlite3.execute()")

    def m_sqlite_executescript(
        self, node: ast.Call, conn: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        (sql,) = self._argc(node, args, 1)
        call = ir.Template(
            template="{0}.execute_batch({1}.as_str()).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
            args=[conn, sql],
            ty=UNIT,
        )
        return self._db_result(node, call, UNIT, "sqlite3.executescript()")

    def m_sqlite_commit(
        self, node: ast.Call, conn: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        call = ir.Template(
            template='{0}.execute_batch("COMMIT").map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))',
            args=[conn],
            ty=UNIT,
        )
        return self._db_result(node, call, UNIT, "sqlite3.commit()")

    def m_sqlite_rollback(
        self, node: ast.Call, conn: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        call = ir.Template(
            template='{0}.execute_batch("ROLLBACK").map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))',
            args=[conn],
            ty=UNIT,
        )
        return self._db_result(node, call, UNIT, "sqlite3.rollback()")

    def m_sqlite_close(
        self, node: ast.Call, conn: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        return ir.Lit(kind="unit")

    # -- PostgreSQL async -> sqlx::PgPool / sqlx::PgConnection / cursor methods -----------
    def _async_db_result(
        self, node: ast.Call, expr_tpl: str, args: list[ir.RExpr], ty: RType, what: str
    ) -> ir.RExpr:
        self.ctx.templates += 1
        if self.catches("RuntimeError"):
            return ir.Template(
                template=f"async {{ {expr_tpl} }}",
                args=args,
                ty=T("Future", ty, T("rt::PyError")),
            )
        self.drift("PY2RS045", node, f"{what} panics on error outside a try")
        return ir.Template(
            template=f"async {{ rt::or_panic({expr_tpl}) }}",
            args=args,
            ty=T("Future", ty),
        )

    def _sqlx_executor_tpl(self, conn: ir.RExpr, exec_kind: str | None = None) -> str:
        if exec_kind == "pgpool" or peel(conn.ty).name == "sqlx::PgPool":
            return "&{0}"
        if (
            exec_kind == "pgconn_deref"
            or conn.ty.name == "&mut"
            or peel(conn.ty).name
            in (
                "sqlx::pool::PoolConnection<sqlx::Postgres>",
                "sqlx::Transaction<'_, sqlx::Postgres>",
            )
        ):
            return "&mut *{0}"
        return "&mut {0}"

    def _bind_arg_tpl(self, idx: int, arg_e: ir.RExpr) -> tuple[str, bool]:
        """Format one `.bind(...)` argument; returns `(expr_text, uses_arg)`."""
        if isinstance(arg_e, ir.Lit) and arg_e.kind == "none":
            return "Option::<serde_json::Value>::None", False
        if isinstance(arg_e, ir.Lit) and arg_e.kind == "str":
            return f"{{{idx}}}", True
        if is_copy(peel(arg_e.ty)):
            return f"{{{idx}}}", True
        return f"({{{idx}}}).clone()", True

    def _sqlx_build_binds(
        self,
        params_nodes: list[ast.expr],
        base_args: list[ir.RExpr],
        query_head: str,
    ) -> tuple[str, list[ir.RExpr]]:
        """Attach `.bind(...)` clauses for literal tuple/list/dict params or a Vec/Map variable."""
        if not params_nodes:
            return query_head, base_args
        # Unwrap a single tuple/list/dict params container (`execute(sql, (a, b))`)
        if len(params_nodes) == 1:
            p0 = params_nodes[0]
            if isinstance(p0, ast.Constant) and p0.value is None:
                return query_head, base_args
            if isinstance(p0, (ast.Tuple, ast.List)):
                params_nodes = list(p0.elts)
            elif isinstance(p0, ast.Dict) and all(k is not None for k in p0.keys):
                params_nodes = list(p0.values)
            else:
                p_expr = self.expr(p0)
                pty = peel(p_expr.ty)
                if pty.name == "Vec":
                    idx = len(base_args)
                    return (
                        f"{{ let mut q = {query_head}; for p in ({{{idx}}}).iter().cloned() {{ q = q.bind(p); }} q }}",
                        [*base_args, p_expr],
                    )
                if pty.name == MAP:
                    idx = len(base_args)
                    return (
                        f"{{ let mut q = {query_head}; for p in ({{{idx}}}).values().cloned() {{ q = q.bind(p); }} q }}",
                        [*base_args, p_expr],
                    )
                idx = len(base_args)
                b_txt, used = self._bind_arg_tpl(idx, p_expr)
                return f"{query_head}.bind({b_txt})", ([*base_args, p_expr] if used else base_args)
        args = list(base_args)
        chain = query_head
        for p_node in params_nodes:
            p_expr = self.expr(p_node)
            idx = len(args)
            b_txt, used = self._bind_arg_tpl(idx, p_expr)
            chain += f".bind({b_txt})"
            if used:
                args.append(p_expr)
        return chain, args

    def _call_cursor(self, node: ast.Call, cur_name: str, method: str) -> ir.RExpr:
        conn_e, exec_kind, rows_var, is_async = self.cursors[cur_name]
        conn_dup = ir.dup(conn_e)
        if method == "close":
            if is_async:
                self.ctx.templates += 1
                return ir.Template(template="async { () }", args=[], ty=T("Future", UNIT))
            return ir.Lit(kind="unit")
        if method == "execute":
            if not node.args:
                raise Unsupported("PY2RS019", "cursor.execute() requires SQL argument", node)
            sql_e = self.expr(node.args[0])
            param_nodes = list(node.args[1:])
            for k in node.keywords:
                if k.arg == "params":
                    param_nodes.append(k.value)
            if is_async:
                exec_tpl = self._sqlx_executor_tpl(conn_dup, exec_kind)
                if rows_var is not None:
                    q_head = "sqlx::query_scalar::<_, serde_json::Value>({1}.as_str())"
                    q_expr, q_args = self._sqlx_build_binds(param_nodes, [conn_dup, sql_e], q_head)
                    tpl = (
                        f"{q_expr}.fetch_all({exec_tpl}).await"
                        f".map(|fetched| {{ {rows_var}.clear(); {rows_var}.extend(fetched); }})"
                        f".map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))"
                    )
                    return self._async_db_result(node, tpl, q_args, UNIT, "cursor.execute()")
                q_head = "sqlx::query({1}.as_str())"
                q_expr, q_args = self._sqlx_build_binds(param_nodes, [conn_dup, sql_e], q_head)
                tpl = (
                    f"{q_expr}.execute({exec_tpl}).await"
                    f".map(|r| r.rows_affected() as i64)"
                    f".map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))"
                )
                return self._async_db_result(node, tpl, q_args, INT, "cursor.execute()")
            # Sync cursor (postgres::Client / duckdb / rusqlite)
            if exec_kind == "pgsync":
                call = ir.Template(
                    template="{0}.execute({1}.as_str(), &[]).map(|n| n as i64).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
                    args=[conn_dup, sql_e],
                    ty=INT,
                )
                return self._db_result(node, call, INT, "cursor.execute()")
            if exec_kind == "duckdb":
                call = ir.Template(
                    template="{0}.execute_batch({1}.as_str()).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
                    args=[conn_dup, sql_e],
                    ty=UNIT,
                )
                return self._db_result(node, call, UNIT, "cursor.execute()")
            call = ir.Template(
                template="{0}.execute({1}.as_str(), []).map(|n| n as i64).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
                args=[conn_dup, sql_e],
                ty=INT,
            )
            return self._db_result(node, call, INT, "cursor.execute()")
        if method == "fetchone" and rows_var is not None:
            self.ctx.templates += 1
            body_tpl = f"if {rows_var}.is_empty() {{ None }} else {{ Some({rows_var}.remove(0)) }}"
            if is_async:
                return ir.Template(
                    template=f"async {{ {body_tpl} }}",
                    args=[],
                    ty=T("Future", option(VALUE)),
                )
            return ir.Template(template=body_tpl, args=[], ty=option(VALUE))
        if method == "fetchall" and rows_var is not None:
            self.ctx.templates += 1
            body_tpl = f"std::mem::take(&mut {rows_var})"
            if is_async:
                return ir.Template(
                    template=f"async {{ {body_tpl} }}",
                    args=[],
                    ty=T("Future", T("Vec", VALUE)),
                )
            return ir.Template(template=body_tpl, args=[], ty=T("Vec", VALUE))
        if method == "fetchmany" and rows_var is not None:
            self.ctx.templates += 1
            n_e = self.expr(node.args[0]) if node.args else int_lit(1)
            body_tpl = f"{{ let n = ({{0}} as usize).min({rows_var}.len()); {rows_var}.drain(..n).collect::<Vec<_>>() }}"
            if is_async:
                return ir.Template(
                    template=f"async {body_tpl}",
                    args=[n_e],
                    ty=T("Future", T("Vec", VALUE)),
                )
            return ir.Template(template=body_tpl, args=[n_e], ty=T("Vec", VALUE))
        raise Unsupported("PY2RS019", f"cursor.{method}()", node)

    def m_pgpool_execute(
        self, node: ast.Call, pool: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        if not node.args:
            raise Unsupported("PY2RS019", "pgpool.execute() requires SQL argument", node)
        sql = args[0]
        param_nodes = list(node.args[1:])
        q_head = "sqlx::query({1}.as_str())"
        q_expr, q_args = self._sqlx_build_binds(param_nodes, [pool, sql], q_head)
        tpl = (
            f"{q_expr}.execute(&{{0}}).await"
            f".map(|r| r.rows_affected() as i64)"
            f".map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))"
        )
        return self._async_db_result(node, tpl, q_args, INT, "pgpool.execute()")

    def m_pgpool_fetch(
        self, node: ast.Call, pool: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        if not node.args:
            raise Unsupported("PY2RS019", "pgpool.fetch() requires SQL argument", node)
        q_expr, q_args = self._sqlx_build_binds(
            list(node.args[1:]),
            [pool, args[0]],
            "sqlx::query_scalar::<_, serde_json::Value>({1}.as_str())",
        )
        tpl = f"{q_expr}.fetch_all(&{{0}}).await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))"
        return self._async_db_result(node, tpl, q_args, T("Vec", VALUE), "pgpool.fetch()")

    def m_pgpool_fetchrow(
        self, node: ast.Call, pool: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        if not node.args:
            raise Unsupported("PY2RS019", "pgpool.fetchrow() requires SQL argument", node)
        q_expr, q_args = self._sqlx_build_binds(
            list(node.args[1:]),
            [pool, args[0]],
            "sqlx::query_scalar::<_, serde_json::Value>({1}.as_str())",
        )
        tpl = f"{q_expr}.fetch_optional(&{{0}}).await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))"
        return self._async_db_result(node, tpl, q_args, option(VALUE), "pgpool.fetchrow()")

    def m_pgpool_fetchval(
        self, node: ast.Call, pool: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return self.m_pgpool_fetchrow(node, pool, args, kw)

    def m_pgpool_close(
        self, node: ast.Call, pool: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        self.ctx.templates += 1
        return ir.Template(template="{0}.close()", args=[pool], ty=T("Future", UNIT))

    def m_pgpool_connection(
        self, node: ast.Call, pool: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        conn_ty = T("sqlx::pool::PoolConnection<sqlx::Postgres>")
        tpl = "{0}.acquire().await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))"
        return self._async_db_result(node, tpl, [pool], conn_ty, "pgpool.connection()")

    def m_pgpool_acquire(
        self, node: ast.Call, pool: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return self.m_pgpool_connection(node, pool, args, kw)

    def m_pgconn_execute(
        self, node: ast.Call, conn: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        if not node.args:
            raise Unsupported("PY2RS019", "pgconn.execute() requires SQL argument", node)
        sql = args[0]
        param_nodes = list(node.args[1:])
        if (p_kw := kw.get("params")) is not None:
            param_nodes.append(p_kw)
        exec_tpl = self._sqlx_executor_tpl(conn)
        q_expr, q_args = self._sqlx_build_binds(
            param_nodes, [conn, sql], "sqlx::query({1}.as_str())"
        )
        tpl = (
            f"{q_expr}.execute({exec_tpl}).await"
            f".map(|r| r.rows_affected() as i64)"
            f".map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))"
        )
        return self._async_db_result(node, tpl, q_args, INT, "pgconn.execute()")

    def m_pgconn_fetch(
        self, node: ast.Call, conn: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        if not node.args:
            raise Unsupported("PY2RS019", "pgconn.fetch() requires SQL argument", node)
        exec_tpl = self._sqlx_executor_tpl(conn)
        q_expr, q_args = self._sqlx_build_binds(
            list(node.args[1:]),
            [conn, args[0]],
            "sqlx::query_scalar::<_, serde_json::Value>({1}.as_str())",
        )
        tpl = f"{q_expr}.fetch_all({exec_tpl}).await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))"
        return self._async_db_result(node, tpl, q_args, T("Vec", VALUE), "pgconn.fetch()")

    def m_pgconn_fetchrow(
        self, node: ast.Call, conn: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        if not node.args:
            raise Unsupported("PY2RS019", "pgconn.fetchrow() requires SQL argument", node)
        exec_tpl = self._sqlx_executor_tpl(conn)
        q_expr, q_args = self._sqlx_build_binds(
            list(node.args[1:]),
            [conn, args[0]],
            "sqlx::query_scalar::<_, serde_json::Value>({1}.as_str())",
        )
        tpl = f"{q_expr}.fetch_optional({exec_tpl}).await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))"
        return self._async_db_result(node, tpl, q_args, option(VALUE), "pgconn.fetchrow()")

    def m_pgconn_fetchval(
        self, node: ast.Call, conn: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        return self.m_pgconn_fetchrow(node, conn, args, kw)

    def m_pgconn_commit(
        self, node: ast.Call, conn: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        exec_tpl = self._sqlx_executor_tpl(conn)
        tpl = f'sqlx::Executor::execute({exec_tpl}, "COMMIT").await.map(|_| ()).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))'
        return self._async_db_result(node, tpl, [conn], UNIT, "pgconn.commit()")

    def m_pgconn_rollback(
        self, node: ast.Call, conn: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        exec_tpl = self._sqlx_executor_tpl(conn)
        tpl = f'sqlx::Executor::execute({exec_tpl}, "ROLLBACK").await.map(|_| ()).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))'
        return self._async_db_result(node, tpl, [conn], UNIT, "pgconn.rollback()")

    def m_pgconn_close(
        self, node: ast.Call, conn: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        tpl = "sqlx::Connection::close({0}).await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))"
        return self._async_db_result(node, tpl, [conn], UNIT, "pgconn.close()")

    # -- PostgreSQL sync (psycopg/psycopg2) -> postgres::Client methods -------------------
    def m_pgsync_execute(
        self, node: ast.Call, client: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        args = self._argc(node, args, 1, 2)
        sql = args[0]
        call = ir.Template(
            template="{0}.execute({1}.as_str(), &[]).map(|n| n as i64).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))",
            args=[client, sql],
            ty=INT,
        )
        return self._db_result(node, call, INT, "postgres.execute()")

    def m_pgsync_commit(
        self, node: ast.Call, client: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        call = ir.Template(
            template='{0}.batch_execute("COMMIT").map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))',
            args=[client],
            ty=UNIT,
        )
        return self._db_result(node, call, UNIT, "postgres.commit()")

    def m_pgsync_rollback(
        self, node: ast.Call, client: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        call = ir.Template(
            template='{0}.batch_execute("ROLLBACK").map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))',
            args=[client],
            ty=UNIT,
        )
        return self._db_result(node, call, UNIT, "postgres.rollback()")

    def m_pgsync_close(
        self, node: ast.Call, client: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        return ir.Lit(kind="unit")

    # -- asyncio concurrency primitives (tokio) -------------------------------------------
    def _lower_asyncio_gather_starred(self, node: ast.Call) -> ir.RExpr | None:
        if len(node.args) != 1 or not isinstance(node.args[0], ast.Starred):
            return None
        for k in node.keywords:
            if k.arg != "return_exceptions" or not (
                isinstance(k.value, ast.Constant) and k.value.value is False
            ):
                return None
        seq = self.expr(node.args[0].value)
        sty = peel(seq.ty)
        if sty.name != "Vec" or not sty.args:
            return None
        elem = peel(sty.args[0])
        self.ctx.templates += 1
        if elem.name == "Future":
            val_ty = arg(elem)
            if len(elem.args) > 1:
                tpl = "async { let mut out = Vec::new(); for fut in {0} { out.push(fut.await?); } Ok::<_, rt::PyError>(out) }"
                return ir.Template(
                    template=tpl, args=[seq], ty=T("Future", T("Vec", val_ty), T("rt::PyError"))
                )
            tpl = "async { let mut out = Vec::new(); for fut in {0} { out.push(fut.await); } out }"
            return ir.Template(template=tpl, args=[seq], ty=T("Future", T("Vec", val_ty)))
        if elem.name == "tokio::task::JoinHandle":
            inner = arg(elem) if elem.args else UNIT
            if inner.name == "Result" and len(inner.args) == 2:
                val_ty = inner.args[0]
                tpl = "async { let mut out = Vec::new(); for h in {0} { let r = h.await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string())).and_then(|v| v)?; out.push(r); } Ok::<_, rt::PyError>(out) }"
                return ir.Template(
                    template=tpl, args=[seq], ty=T("Future", T("Vec", val_ty), T("rt::PyError"))
                )
            tpl = "{ let mut out = Vec::new(); for h in {0} { out.push(h.await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))?); } Ok::<_, rt::PyError>(out) }"
            if self.catches("RuntimeError"):
                return ir.Template(
                    template=f"async {tpl}",
                    args=[seq],
                    ty=T("Future", T("Vec", inner), T("rt::PyError")),
                )
            self.drift("PY2RS045", node, "asyncio.gather(*tasks) panics on JoinError outside a try")
            tpl_panic = "async { let mut out = Vec::new(); for h in {0} { out.push(rt::or_panic(h.await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string())))); } out }"
            return ir.Template(template=tpl_panic, args=[seq], ty=T("Future", T("Vec", inner)))
        return None

    def _lower_asyncio_gather(self, node: ast.Call) -> ir.RExpr | None:
        if not node.args:
            return None
        for k in node.keywords:
            if k.arg != "return_exceptions" or not (
                isinstance(k.value, ast.Constant) and k.value.value is False
            ):
                return None
        items = [self.expr(a) for a in node.args]
        val_types: list[RType] = []
        any_fallible = False
        kinds: list[str] = []
        for it in items:
            fty = peel(it.ty)
            if fty.name == "Future":
                val_types.append(arg(fty))
                fallible = len(fty.args) > 1
                any_fallible = any_fallible or fallible
                kinds.append("fut_err" if fallible else "fut_ok")
            elif fty.name == "tokio::task::JoinHandle":
                inner = arg(fty) if fty.args else UNIT
                if inner.name == "Result" and len(inner.args) == 2:
                    val_types.append(inner.args[0])
                    any_fallible = True
                    kinds.append("task_err")
                else:
                    val_types.append(inner)
                    kinds.append("task_ok")
            else:
                return None
        self.ctx.templates += 1
        out_ty = T("tuple", *val_types)
        if len(items) == 1:
            if kinds[0] == "fut_err":
                return ir.Template(
                    template="async { Ok::<_, rt::PyError>(({0}.await?,)) }",
                    args=items,
                    ty=T("Future", out_ty, T("rt::PyError")),
                )
            if kinds[0] == "fut_ok":
                return ir.Template(
                    template="async { ({0}.await,) }", args=items, ty=T("Future", out_ty)
                )
            return None
        parts: list[str] = []
        for i, k in enumerate(kinds):
            if any_fallible:
                if k == "fut_err":
                    parts.append(f"{{{i}}}")
                elif k == "fut_ok":
                    parts.append(f"async {{ Ok::<_, rt::PyError>({{{i}}}.await) }}")
                elif k == "task_err":
                    parts.append(
                        f"async {{ {{{i}}}.await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string())).and_then(|r| r) }}"
                    )
                else:
                    parts.append(
                        f"async {{ {{{i}}}.await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string())) }}"
                    )
            elif k == "fut_ok":
                parts.append(f"{{{i}}}")
            else:
                parts.append(
                    f"async {{ rt::or_panic({{{i}}}.await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))) }}"
                )
        joined = ", ".join(parts)
        if any_fallible:
            return ir.Template(
                template=f"async {{ tokio::try_join!({joined}) }}",
                args=items,
                ty=T("Future", out_ty, T("rt::PyError")),
            )
        return ir.Template(
            template=f"async {{ tokio::join!({joined}) }}",
            args=items,
            ty=T("Future", out_ty),
        )

    def _lower_asyncio_wait_for(self, node: ast.Call) -> ir.RExpr | None:
        if not node.args or len(node.args) > 2:
            return None
        timeout_node: ast.expr | None = node.args[1] if len(node.args) == 2 else None
        for k in node.keywords:
            if k.arg == "timeout" and timeout_node is None:
                timeout_node = k.value
            else:
                return None
        if timeout_node is None:
            return None
        coro = self.expr(node.args[0])
        fty = peel(coro.ty)
        if fty.name != "Future":
            return None
        if isinstance(timeout_node, ast.Constant) and timeout_node.value is None:
            return coro
        timeout_e = self.expr(timeout_node)
        if peel(timeout_e.ty) not in (INT, FLOAT):
            return None
        timeout_e = self.coerce(timeout_e, FLOAT, promote=True)
        val_ty = arg(fty)
        fallible = len(fty.args) > 1
        self.ctx.templates += 1
        base = 'tokio::time::timeout(std::time::Duration::from_secs_f64({1}), {0}).await.map_err(|_| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, "TimeoutError"))'
        if fallible:
            tpl = f"{base}.and_then(|r| r)"
            return ir.Template(
                template=f"async {{ {tpl} }}",
                args=[coro, timeout_e],
                ty=T("Future", val_ty, T("rt::PyError")),
            )
        return self._async_db_result(node, base, [coro, timeout_e], val_ty, "asyncio.wait_for()")

    def _lower_asyncio_create_task(self, node: ast.Call) -> ir.RExpr | None:
        if len(node.args) != 1:
            return None
        for k in node.keywords:
            if k.arg not in ("name", "context"):
                return None
        coro = self.expr(node.args[0])
        fty = peel(coro.ty)
        if fty.name != "Future":
            return None
        val_ty = arg(fty)
        inner = T("Result", val_ty, T("rt::PyError")) if len(fty.args) > 1 else val_ty
        self.ctx.templates += 1
        return ir.Template(
            template="tokio::spawn({0})",
            args=[coro],
            ty=T("tokio::task::JoinHandle", inner),
        )

    def _lower_asyncio_to_thread(self, node: ast.Call) -> ir.RExpr | None:
        if not node.args or not isinstance(node.args[0], ast.Name):
            return None
        sig = self.ctx.sigs.get(node.args[0].id)
        if sig is None or sig.is_async:
            return None
        synth = ast.Call(func=node.args[0], args=list(node.args[1:]), keywords=list(node.keywords))
        ast.copy_location(synth, node)
        bound = self._bind(synth, sig)
        call = ir.Call(
            func=ir.Path(path=sig.rust),
            args=[self._pass(p, bound[p.name]) for p in sig.params],
            ty=sig.ret,
        )
        self.ctx.templates += 1
        if sig.fallible:
            tpl = "tokio::task::spawn_blocking(move || {0}).await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string())).and_then(|r| r)"
            return ir.Template(
                template=f"async {{ {tpl} }}",
                args=[call],
                ty=T("Future", sig.ret, T("rt::PyError")),
            )
        tpl = "tokio::task::spawn_blocking(move || {0}).await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))"
        return self._async_db_result(node, tpl, [call], sig.ret, "asyncio.to_thread()")

    def m_task_cancel(
        self, node: ast.Call, task: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0, 1)
        self.ctx.templates += 1
        return ir.Template(template="{ {0}.abort(); true }", args=[task], ty=BOOL)

    def m_task_done(
        self, node: ast.Call, task: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        return ir.method(task, "is_finished", ty=BOOL)

    def m_task_cancelled(
        self, node: ast.Call, task: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        return ir.method(task, "is_finished", ty=BOOL)

    def m_asynclock_acquire(
        self, node: ast.Call, lock: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        self.ctx.templates += 1
        return ir.Template(
            template="async { let _ = {0}.lock().await; true }", args=[lock], ty=T("Future", BOOL)
        )

    def m_asynclock_release(
        self, node: ast.Call, lock: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        return ir.Lit(kind="unit")

    def m_asynclock_locked(
        self, node: ast.Call, lock: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        self.ctx.templates += 1
        return ir.Template(template="{0}.try_lock().is_err()", args=[lock], ty=BOOL)

    def m_asyncsem_acquire(
        self, node: ast.Call, sem: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        tpl = "{0}.acquire().await.map(|_| true).map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))"
        return self._async_db_result(node, tpl, [sem], BOOL, "Semaphore.acquire()")

    def m_asyncsem_release(
        self, node: ast.Call, sem: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        return ir.method(sem, "add_permits", ir.lit("int", 1, T("usize"), None), ty=UNIT)

    def m_asyncsem_locked(
        self, node: ast.Call, sem: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        self.ctx.templates += 1
        return ir.Template(template="{0}.available_permits() == 0", args=[sem], ty=BOOL)

    def m_asyncevent_set(
        self, node: ast.Call, ev: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        return ir.method(ev, "notify_waiters", ty=UNIT)

    def m_asyncevent_wait(
        self, node: ast.Call, ev: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        self.ctx.templates += 1
        return ir.Template(
            template="async { {0}.notified().await; true }", args=[ev], ty=T("Future", BOOL)
        )

    def m_asyncevent_clear(
        self, node: ast.Call, ev: ir.RExpr, args: list[ir.RExpr], kw: KwBag
    ) -> ir.RExpr:
        self._argc(node, args, 0)
        return ir.Lit(kind="unit")
