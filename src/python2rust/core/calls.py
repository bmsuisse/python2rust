"""Call lowering: local functions, model construction, builtins, library map, str/list/dict/set methods."""

from __future__ import annotations

import ast
import re

from . import fstrings
from .context import FuncSig, ModelInfo, ParamSig
from .exprs import ExprLowerer
from .lowerer import Unsupported
from .rtypes import BOOL, FLOAT, INT, STR, UNIT, UNKNOWN, RE, RType, T, arg
from .types import dotted

KIND = {"String": "str", "Vec": "list", "HashMap": "dict", "HashSet": "set"}
SLOT = re.compile(r"\{(\d+)\}")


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
    def expr_Call(self, node: ast.Call) -> RE:
        if any(isinstance(a, ast.Starred) for a in node.args) or any(k.arg is None for k in node.keywords):
            raise Unsupported("PY2RS034", "argument unpacking (*xs / **kw) in a call", node)
        if isinstance(node.func, ast.Name):
            return self._call_name(node, node.func.id)
        if isinstance(node.func, ast.Attribute):
            return self._call_attr(node, node.func)
        raise Unsupported("PY2RS019", "call of a computed callee", node)

    # -- names ----------------------------------------------------------------------------
    def _call_name(self, node: ast.Call, name: str) -> RE:
        var = self.lookup(name)
        if var:
            args = ", ".join(self.own(self.expr(a)).code for a in node.args)
            return RE(f"{var.rust}({args})", UNKNOWN)
        if name in self.ctx.sigs:
            return self._call_local(node, self.ctx.sigs[name])
        if name in self.ctx.models:
            return self._construct(node, self.ctx.models[name])
        handler = getattr(self, f"b_{name}", None)
        if handler:
            kw = KwBag(node)
            result = handler(node, [self.expr(a) for a in node.args], kw)
            kw.finish(node)
            return result
        entry = self.ctx.cfg.library_map.get(self.ctx.resolve(name))
        if entry:
            return self._library(node, entry)
        raise Unsupported("PY2RS019", f"call to unknown function {name}()", node)

    def _library(self, node: ast.Call, entry: dict[str, str]) -> RE:
        args = [self.own(self.expr(a)) for a in node.args]
        if node.keywords:
            raise Unsupported("PY2RS019", "keyword arguments to a library_map function", node)
        code = SLOT.sub(lambda m: args[int(m[1])].paren() if int(m[1]) < len(args) else "", entry["rust"])
        kinds = {"int": INT, "float": FLOAT, "str": STR, "bool": BOOL}
        return RE(code, kinds.get(entry.get("returns", ""), UNKNOWN), atom=False)

    def _call_local(self, node: ast.Call, sig: FuncSig) -> RE:
        bound = self._bind(node, sig)
        return RE(f"{sig.rust}({', '.join(self._pass(p, bound[p.name]) for p in sig.params)})", sig.ret)

    def _bind(self, node: ast.Call, sig: FuncSig) -> dict[str, RE]:
        plain = [p for p in sig.params if p.kind in ("pos", "kwonly")]
        vararg = next((p for p in sig.params if p.kind == "vararg"), None)
        kwarg = next((p for p in sig.params if p.kind == "kwarg"), None)
        positional = [p for p in plain if p.kind == "pos"]
        values = [self.expr(a) for a in node.args]
        bound: dict[str, RE] = {p.name: v for p, v in zip(positional, values)}
        extras = values[len(positional):]
        if extras and not vararg:
            raise Unsupported("PY2RS019", f"too many arguments to {sig.name}()", node)
        extra_kw: list[tuple[str, RE]] = []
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
                    raise Unsupported("PY2RS019", f"missing argument {p.name} in call to {sig.name}()", node)
                bound[p.name] = self.expr(p.default)
        if vararg:
            items = [self.coerce(e, arg(vararg.ty)).code for e in extras]
            bound[vararg.name] = RE(f"vec![{', '.join(items)}]" if items else "Vec::new()", vararg.ty)
        if kwarg:
            pairs = [f'("{k}".to_string(), {self.coerce(e, arg(kwarg.ty, 1)).code})' for k, e in extra_kw]
            bound[kwarg.name] = RE(f"HashMap::from([{', '.join(pairs)}])" if pairs else "HashMap::new()", kwarg.ty)
        return bound

    def _pass(self, p: ParamSig, e: RE) -> str:
        if p.conv == "&":
            return self.ref_of(e)
        if p.conv == "&mut":
            return e.code if e.ref == "&mut" else f"&mut {e.paren()}"
        return self.coerce(e, p.ty).code

    def _construct(self, node: ast.Call, model: ModelInfo) -> RE:
        fields = list(model.fields.values())
        if len(node.args) > len(fields):
            raise Unsupported("PY2RS019", f"too many arguments to {model.rust}()", node)
        given = {f.py_name: self.expr(a) for f, a in zip(fields, node.args)}
        for k in node.keywords:
            if k.arg not in model.fields or k.arg in given:
                raise Unsupported("PY2RS019", f"unknown or repeated field {k.arg}", node)
            given[k.arg] = self.expr(k.value)
        parts = []
        for f in fields:
            if f.py_name in given:
                value = self.coerce(given[f.py_name], f.ty).code
            elif f.default is not None:
                value = f.default
            else:
                raise Unsupported("PY2RS019", f"missing required field {f.py_name} of {model.rust}", node)
            parts.append(f"{f.rust}: {value}")
        return RE(f"{model.rust} {{ {', '.join(parts)} }}", T(model.rust))

    # -- attribute calls ------------------------------------------------------------------
    def _call_attr(self, node: ast.Call, f: ast.Attribute) -> RE:
        name = dotted(f)
        if name and not self.lookup(name.split(".")[0]):
            entry = self.ctx.cfg.library_map.get(self.ctx.resolve(name)) or self.ctx.cfg.library_map.get(name)
            if entry:
                return self._library(node, entry)
        recv = self.expr(f.value)
        handler = getattr(self, f"m_{KIND.get(recv.ty.name, 'none')}_{f.attr}", None)
        if handler is None:
            raise Unsupported("PY2RS019", f"method .{f.attr}() on a value of type {recv.ty.rust()}", node)
        kw = KwBag(node)
        result = handler(node, recv, [self.expr(a) for a in node.args], kw)
        kw.finish(node)
        return result

    def _argc(self, node: ast.Call, args: list[RE], lo: int, hi: int | None = None) -> list[RE]:
        if not lo <= len(args) <= (lo if hi is None else hi):
            raise Unsupported("PY2RS019", f"unexpected argument count in {ast.unparse(node.func)}()", node)
        return args

    def _mut(self, e: RE) -> str:
        return e.code if e.ref == "&mut" else f"&mut {e.paren()}"

    def _refine(self, target: ast.expr, ty: RType) -> None:
        if isinstance(target, ast.Name):
            var = self.lookup(target.id)
            if var and not var.ty.known:
                var.ty = ty

    # -- builtins -------------------------------------------------------------------------
    def b_len(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        (x,) = self._argc(node, args, 1)
        tail = {"String": ".chars().count()", "Iter": ".count()"}.get(x.ty.name, ".len()")
        if x.ty.name not in ("String", "Iter", "Vec", "HashMap", "HashSet"):
            raise Unsupported("PY2RS019", f"len() of {x.ty.rust()}", node)
        return RE(f"{x.paren()}{tail} as i64", INT, atom=False, nonneg=True)

    def b_range(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        v = [self.val(a) for a in self._argc(node, args, 1, 3)]
        if any(a.ty != INT for a in v):
            raise Unsupported("PY2RS019", "range() with non-int arguments", node)
        if len(v) == 1:
            return RE(f"(0..{v[0].paren()})", T("Iter", INT))
        if len(v) == 2:
            return RE(f"({v[0].paren()}..{v[1].paren()})", T("Iter", INT))
        step = v[2].lit[1] if v[2].lit else 0  # type: ignore[index]
        if step > 0:  # type: ignore[operator]
            return RE(f"({v[0].paren()}..{v[1].paren()}).step_by({step})", T("Iter", INT))
        if step < 0:  # type: ignore[operator]
            return RE(f"({v[1].paren()} + 1..={v[0].paren()}).rev().step_by({-step})", T("Iter", INT))  # type: ignore[operator]
        raise Unsupported("PY2RS019", "range() needs a literal non-zero step", node)

    def b_enumerate(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        args = self._argc(node, args, 1, 2)
        it = self.as_iter(args[0], node)
        start = kw.get("start")
        first = self.val(args[1]).code if len(args) == 2 else self.val(self.expr(start)).code if start else "0"
        offset = "" if first == "0" else f" + {first}"
        ty = T("Iter", T("tuple", INT, arg(it.ty)))
        return RE(f"{it.code}.enumerate().map(|(i, x)| (i as i64{offset}, x))", ty)

    def b_zip(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        its = [self.as_iter(a, node) for a in self._argc(node, args, 2, 3)]
        ty = T("Iter", T("tuple", *(arg(i.ty) for i in its)))
        if len(its) == 2:
            return RE(f"{its[0].code}.zip({its[1].code})", ty)
        return RE(f"{its[0].code}.zip({its[1].code}).zip({its[2].code}).map(|((a, b), c)| (a, b, c))", ty)

    def b_reversed(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        it = self.as_iter(self._argc(node, args, 1)[0], node)
        return RE(f"{it.code}.rev()", it.ty)

    def _flag(self, node: ast.expr | None) -> str:
        return self.cond(node).code if node is not None else "false"

    def b_sorted(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        it = self.as_iter(self._argc(node, args, 1)[0], node)
        key, rev = kw.get("key"), self._flag(kw.get("reverse"))
        if key is None:
            return RE(f"py::sorted({it.code}, {rev})", T("Vec", arg(it.ty)))
        if not isinstance(key, ast.Lambda):
            raise Unsupported("PY2RS019", "sorted(key=...) needs a lambda", node)
        fn = self.expr_Lambda(key, [arg(it.ty)])
        return RE(f"py::sorted_by_key({it.code}, {fn.code}, {rev})", T("Vec", arg(it.ty)))

    def _minmax(self, which: str, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        if kw.get("key") is not None:
            raise Unsupported("PY2RS019", f"{which}(key=...)", node)
        default = kw.get("default")
        if len(args) > 1:
            items = [self.own(a) for a in args]
            return RE(f"py::{which}([{', '.join(i.code for i in items)}])", items[0].ty)
        it = self.as_iter(self._argc(node, args, 1)[0], node)
        if default is not None:
            d = self.coerce(self.expr(default), arg(it.ty))
            return RE(f"py::{which}_opt({it.code}).unwrap_or({d.code})", arg(it.ty))
        return RE(f"py::{which}({it.code})", arg(it.ty))

    def b_min(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        return self._minmax("min", node, args, kw)

    def b_max(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        return self._minmax("max", node, args, kw)

    def b_sum(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        it = self.as_iter(args[0], node) if args else self.as_iter(self.expr(kw.items["iterable"]), node)
        ty = arg(it.ty)
        if ty not in (INT, FLOAT):
            raise Unsupported("PY2RS019", f"sum() over {ty.rust()}", node)
        start = f" + {self.val(args[1]).paren()}" if len(args) > 1 else ""
        return RE(f"{it.code}.sum::<{ty.rust()}>(){start}", ty, atom=not start)

    def _quantifier(self, which: str, node: ast.Call, args: list[RE]) -> RE:
        it = self.as_iter(self._argc(node, args, 1)[0], node)
        ety = arg(it.ty)
        test = "b" if ety == BOOL else self.truthy(RE("b", ety), node).code
        return RE(f"{it.code}.{which}(|b| {test})", BOOL)

    def b_any(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        return self._quantifier("any", node, args)

    def b_all(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        return self._quantifier("all", node, args)

    def b_abs(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        x = self.val(self._argc(node, args, 1)[0])
        if x.ty not in (INT, FLOAT):
            raise Unsupported("PY2RS019", f"abs() of {x.ty.rust()}", node)
        return RE(f"{x.paren()}.abs()", x.ty, nonneg=True)

    def b_round(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        x = self.coerce(self.val(self._argc(node, args, 1)[0]), FLOAT)
        return RE(f"py::round({x.code})", INT)

    def b_int(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        x = self.val(self._argc(node, args, 1)[0])
        if x.ty == STR:
            return RE(f'{x.paren()}.trim().parse::<i64>().expect("ValueError: invalid literal for int()")', INT)
        if x.ty in (FLOAT, BOOL):
            return RE(f"{x.paren()} as i64", INT, atom=False)
        if x.ty == INT:
            return x
        raise Unsupported("PY2RS019", f"int() of {x.ty.rust()}", node)

    def b_float(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        x = self.val(self._argc(node, args, 1)[0])
        if x.ty == STR:
            return RE(f'{x.paren()}.trim().parse::<f64>().expect("ValueError: could not convert string to float")', FLOAT)
        if x.ty in (INT, FLOAT):
            return self.coerce(x, FLOAT)
        raise Unsupported("PY2RS019", f"float() of {x.ty.rust()}", node)

    def b_str(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        x = self._argc(node, args, 1)[0]
        if x.ty == STR:
            return self.own(x)
        code = fstrings.display(self, x, node)
        return RE(code if code.startswith("py::") and x.ty == FLOAT else f"{code}.to_string()", STR)

    def b_bool(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        return self.truthy(self._argc(node, args, 1)[0], node)

    def b_repr(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        x = self._argc(node, args, 1)[0]
        if x.ty == STR:
            return RE(f"py::repr_str({self.as_str(x)})", STR)
        return self.b_str(node, args, kw)

    def b_list(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        if not args:
            return RE("Vec::new()", T("Vec", UNKNOWN))
        it = self.as_iter(self._argc(node, args, 1)[0], node)
        return RE(f"{it.code}.collect::<Vec<{arg(it.ty).rust()}>>()", T("Vec", arg(it.ty)))

    b_tuple = b_list

    def b_set(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        if not args:
            return RE("HashSet::new()", T("HashSet", UNKNOWN))
        it = self.as_iter(self._argc(node, args, 1)[0], node)
        return RE(f"{it.code}.collect::<HashSet<{arg(it.ty).rust()}>>()", T("HashSet", arg(it.ty)))

    def b_dict(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        if not args:
            return RE("HashMap::new()", T("HashMap", UNKNOWN, UNKNOWN))
        it = self.as_iter(self._argc(node, args, 1)[0], node)
        pair = arg(it.ty)
        if pair.name != "tuple" or len(pair.args) != 2:
            raise Unsupported("PY2RS019", "dict() needs an iterable of pairs", node)
        ty = T("HashMap", *pair.args)
        return RE(f"{it.code}.collect::<{ty.rust()}>()", ty)

    def b_ord(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        x = self._argc(node, args, 1)[0]
        return RE(f'{x.paren()}.chars().next().expect("TypeError: ord() expected a character") as i64', INT, atom=False)

    def b_chr(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        x = self.val(self._argc(node, args, 1)[0])
        return RE(f'char::from_u32({x.paren()} as u32).expect("ValueError: chr() arg not in range").to_string()', STR)

    def b_print(self, node: ast.Call, args: list[RE], kw: KwBag) -> RE:
        if kw.items:
            raise Unsupported("PY2RS019", "print() with keyword arguments", node)
        shown = [fstrings.display(self, a, node) for a in args]
        fmt = " ".join(["{}"] * len(shown))
        return RE(f'println!("{fmt}"{"".join(", " + s for s in shown)})', UNIT)

    # -- str methods ----------------------------------------------------------------------
    def m_str_split(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        args = self._argc(node, args, 0, 2)
        limit = kw.get("maxsplit")
        sep = args[0] if args else None
        if len(args) == 2 or limit is not None:
            n = self.val(args[1] if len(args) == 2 else self.expr(limit)).paren()  # type: ignore[arg-type]
            if sep is None:
                raise Unsupported("PY2RS019", "split(None, maxsplit)", node)
            head = f"{s.paren()}.splitn(({n} + 1) as usize, {self.ref_of(sep)})"
        else:
            head = f"{s.paren()}.split({self.ref_of(sep)})" if sep else f"{s.paren()}.split_whitespace()"
        return RE(f"{head}.map(|p| p.to_string()).collect::<Vec<String>>()", T("Vec", STR))

    def _trim(self, name: str, node: ast.Call, s: RE, args: list[RE]) -> RE:
        args = self._argc(node, args, 0, 1)
        if not args:
            return RE(f"{s.paren()}.{name}().to_string()", STR)
        chars = args[0]
        return RE(f"{s.paren()}.{name}_matches(|c: char| {chars.paren()}.contains(c)).to_string()", STR)

    def m_str_strip(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        return self._trim("trim", node, s, args)

    def m_str_lstrip(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        return self._trim("trim_start", node, s, args)

    def m_str_rstrip(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        return self._trim("trim_end", node, s, args)

    def m_str_join(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        (parts,) = self._argc(node, args, 1)
        if arg(parts.ty) != STR:
            raise Unsupported("PY2RS019", f"str.join over {parts.ty.rust()}", node)
        if parts.ty.name == "Vec":
            return RE(f"{parts.paren()}.join({self.as_str(s)})", STR)
        return RE(f"{self.as_iter(parts, node).paren()}.collect::<Vec<String>>().join({self.as_str(s)})", STR)

    def m_str_replace(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        args = self._argc(node, args, 2, 3)
        old, new = self.ref_of(args[0]), self.as_str(args[1])
        if len(args) == 3:
            return RE(f"{s.paren()}.replacen({old}, {new}, {self.val(args[2]).paren()} as usize)", STR)
        return RE(f"{s.paren()}.replace({old}, {new})", STR)

    def _affix(self, rust: str, node: ast.Call, s: RE, args: list[RE]) -> RE:
        (x,) = self._argc(node, args, 1)
        if x.ty != STR:
            raise Unsupported("PY2RS019", f"{rust} with a {x.ty.rust()} argument", node)
        return RE(f"{s.paren()}.{rust}({self.ref_of(x)})", BOOL)

    def m_str_startswith(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        return self._affix("starts_with", node, s, args)

    def m_str_endswith(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        return self._affix("ends_with", node, s, args)

    def m_str_lower(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        return RE(f"{s.paren()}.to_lowercase()", STR)

    def m_str_upper(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        return RE(f"{s.paren()}.to_uppercase()", STR)

    def m_str_find(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        (x,) = self._argc(node, args, 1)
        return RE(f"py::str_find({self.ref_of(s)}, {self.ref_of(x)})", INT)

    def m_str_count(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        (x,) = self._argc(node, args, 1)
        return RE(f"{s.paren()}.matches({self.ref_of(x)}).count() as i64", INT, atom=False, nonneg=True)

    def _predicate(self, test: str, node: ast.Call, s: RE, args: list[RE]) -> RE:
        self._argc(node, args, 0)
        return RE(f"(!{s.paren()}.is_empty() && {s.paren()}.chars().all(|c| c.{test}()))", BOOL)

    def m_str_isdigit(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        return self._predicate("is_ascii_digit", node, s, args)

    def m_str_isalpha(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        return self._predicate("is_alphabetic", node, s, args)

    def m_str_isalnum(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        return self._predicate("is_alphanumeric", node, s, args)

    def m_str_isspace(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        return self._predicate("is_whitespace", node, s, args)

    def _unaffix(self, rust: str, node: ast.Call, s: RE, args: list[RE]) -> RE:
        (x,) = self._argc(node, args, 1)
        text = self.as_str(s)
        return RE(f"{text}.{rust}({self.ref_of(x)}).unwrap_or({text}).to_string()", STR)

    def m_str_removeprefix(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        return self._unaffix("strip_prefix", node, s, args)

    def m_str_removesuffix(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        return self._unaffix("strip_suffix", node, s, args)

    # -- list methods ---------------------------------------------------------------------
    def m_list_append(self, node: ast.Call, xs: RE, args: list[RE], kw: KwBag) -> RE:
        (x,) = self._argc(node, args, 1)
        item = self.coerce(x, arg(xs.ty))
        self._refine(node.func.value, T("Vec", item.ty))  # type: ignore[attr-defined]
        return RE(f"{xs.paren()}.push({item.code})", UNIT)

    def m_list_extend(self, node: ast.Call, xs: RE, args: list[RE], kw: KwBag) -> RE:
        (it,) = self._argc(node, args, 1)
        items = self.as_iter(it, node)
        self._refine(node.func.value, T("Vec", arg(items.ty)))  # type: ignore[attr-defined]
        return RE(f"{xs.paren()}.extend({items.code})", UNIT)

    def m_list_pop(self, node: ast.Call, xs: RE, args: list[RE], kw: KwBag) -> RE:
        args = self._argc(node, args, 0, 1)
        if not args:
            return RE(f'{xs.paren()}.pop().expect("IndexError: pop from empty list")', arg(xs.ty), atom=False)
        return RE(f"{xs.paren()}.remove(py::idx({self.val(args[0]).code}, {xs.paren()}.len()))", arg(xs.ty))

    def m_list_sort(self, node: ast.Call, xs: RE, args: list[RE], kw: KwBag) -> RE:
        self._argc(node, args, 0)
        key, rev = kw.get("key"), self._flag(kw.get("reverse"))
        if key is None:
            return RE(f"py::sort({self._mut(xs)}, {rev})", UNIT)
        if not isinstance(key, ast.Lambda):
            raise Unsupported("PY2RS019", "sort(key=...) needs a lambda", node)
        fn = self.expr_Lambda(key, [arg(xs.ty)])
        return RE(f"py::sort_by_key({self._mut(xs)}, {fn.code}, {rev})", UNIT)

    def m_list_reverse(self, node: ast.Call, xs: RE, args: list[RE], kw: KwBag) -> RE:
        return RE(f"{xs.paren()}.reverse()", UNIT)

    def m_list_clear(self, node: ast.Call, xs: RE, args: list[RE], kw: KwBag) -> RE:
        return RE(f"{xs.paren()}.clear()", UNIT)

    def m_list_copy(self, node: ast.Call, xs: RE, args: list[RE], kw: KwBag) -> RE:
        return self.own(xs)

    # -- dict methods ---------------------------------------------------------------------
    def m_dict_get(self, node: ast.Call, d: RE, args: list[RE], kw: KwBag) -> RE:
        args = self._argc(node, args, 1, 2)
        k, v = arg(d.ty, 0), arg(d.ty, 1)
        found = f"{d.paren()}.get({self.ref_of(args[0])}).cloned()"
        if len(args) == 1 or (args[1].lit and args[1].lit[0] == "none"):
            return RE(found, T("Option", v))
        return RE(f"{found}.unwrap_or({self.coerce(args[1], v).code})", v)

    def m_dict_setdefault(self, node: ast.Call, d: RE, args: list[RE], kw: KwBag) -> RE:
        k, v = self._argc(node, args, 2)
        k2, v2 = self.coerce(k, arg(d.ty, 0)), self.coerce(v, arg(d.ty, 1))
        return RE(f"{d.paren()}.entry({k2.code}).or_insert({v2.code}).clone()", arg(d.ty, 1))

    def m_dict_pop(self, node: ast.Call, d: RE, args: list[RE], kw: KwBag) -> RE:
        args = self._argc(node, args, 1, 2)
        taken = f"{d.paren()}.remove({self.ref_of(args[0])})"
        if len(args) == 1:
            return RE(f'{taken}.expect("KeyError")', arg(d.ty, 1), atom=False)
        return RE(f"{taken}.unwrap_or({self.coerce(args[1], arg(d.ty, 1)).code})", arg(d.ty, 1))

    def m_dict_items(self, node: ast.Call, d: RE, args: list[RE], kw: KwBag) -> RE:
        return RE(f"{d.paren()}.iter().map(|(k, v)| (k.clone(), v.clone()))", T("Iter", T("tuple", *d.ty.args)))

    def m_dict_keys(self, node: ast.Call, d: RE, args: list[RE], kw: KwBag) -> RE:
        return RE(f"{d.paren()}.keys().cloned()", T("Iter", arg(d.ty, 0)))

    def m_dict_values(self, node: ast.Call, d: RE, args: list[RE], kw: KwBag) -> RE:
        return RE(f"{d.paren()}.values().cloned()", T("Iter", arg(d.ty, 1)))

    def m_dict_update(self, node: ast.Call, d: RE, args: list[RE], kw: KwBag) -> RE:
        (other,) = self._argc(node, args, 1)
        return RE(f"{d.paren()}.extend({self.own(other).code})", UNIT)

    def m_dict_clear(self, node: ast.Call, d: RE, args: list[RE], kw: KwBag) -> RE:
        return RE(f"{d.paren()}.clear()", UNIT)

    def m_dict_copy(self, node: ast.Call, d: RE, args: list[RE], kw: KwBag) -> RE:
        return self.own(d)

    # -- set methods ----------------------------------------------------------------------
    def m_set_add(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        (x,) = self._argc(node, args, 1)
        item = self.coerce(x, arg(s.ty))
        self._refine(node.func.value, T("HashSet", item.ty))  # type: ignore[attr-defined]
        return RE(f"{s.paren()}.insert({item.code})", UNIT)

    def m_set_discard(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        (x,) = self._argc(node, args, 1)
        return RE(f"{s.paren()}.remove({self.ref_of(x)})", UNIT)

    def m_set_update(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        (it,) = self._argc(node, args, 1)
        return RE(f"{s.paren()}.extend({self.as_iter(it, node).code})", UNIT)

    def m_set_clear(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        return RE(f"{s.paren()}.clear()", UNIT)

    def m_set_copy(self, node: ast.Call, s: RE, args: list[RE], kw: KwBag) -> RE:
        return self.own(s)
