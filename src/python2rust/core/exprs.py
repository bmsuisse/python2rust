"""Expression lowering: ast.expr -> RE (Rust code + Python-level type)."""

from __future__ import annotations

import ast

from . import fstrings
from .diagnostics import rust_escape
from .lowerer import Lowerer, Unsupported
from .rtypes import (
    BOOL, BYTES, FLOAT, INT, STR, UNIT, UNKNOWN, RE, RType, T, arg, unify,
)  # fmt: skip
from .types import dotted

I64_MAX = 2**63 - 1
ARITH = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*"}
BITS = {ast.BitAnd: "&", ast.BitOr: "|", ast.BitXor: "^", ast.LShift: "<<", ast.RShift: ">>"}
CMP = {ast.Eq: "==", ast.NotEq: "!=", ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">="}
SIMPLE_NODES = (ast.Name, ast.Constant, ast.Attribute)


class ExprLowerer(Lowerer):
    def expr(self, node: ast.expr) -> RE:
        handler = getattr(self, f"expr_{type(node).__name__}", None)
        if handler is None:
            raise Unsupported("PY2RS004", f"{type(node).__name__} expression", node)
        return handler(node)

    # -- literals and names ---------------------------------------------------------------
    def expr_Constant(self, node: ast.Constant) -> RE:
        v = node.value
        if v is None:
            return RE("None", T("Option", UNKNOWN), lit=("none", None))
        if isinstance(v, bool):
            return RE("true" if v else "false", BOOL, lit=("bool", v))
        if isinstance(v, int):
            if v > I64_MAX:
                raise Unsupported("PY2RS009", "integer literal outside the i64 range", node)
            return RE(str(v), INT, nonneg=True, lit=("int", v))
        if isinstance(v, float):
            return RE(_float_literal(v), FLOAT, lit=("float", v))
        if isinstance(v, str):
            return RE(f'"{rust_escape(v)}"', STR, ref="&", lit=("str", v))
        if isinstance(v, bytes):
            body = "".join(f"\\x{b:02x}" for b in v)
            return RE(f'b"{body}"', BYTES, ref="&")
        raise Unsupported("PY2RS004", f"{type(v).__name__} literal", node)

    def expr_Name(self, node: ast.Name) -> RE:
        var = self.lookup(node.id)
        if var:
            return RE(var.rust, var.ty, ref=var.ref, place=True)
        const = self.ctx.consts.get(node.id)
        if const:
            return RE(const.rust, const.ty, ref=const.ref, atom=not const.ref)
        raise Unsupported("PY2RS004", f"unresolved name {node.id}", node)

    def expr_Attribute(self, node: ast.Attribute) -> RE:
        if isinstance(node.value, ast.Name):
            enum = self.ctx.enums.get(node.value.id)
            if enum and node.attr in enum.members:
                return RE(f"{enum.rust}::{enum.members[node.attr]}", T(enum.rust))
        name = dotted(node)
        root = name.split(".")[0]
        entry = self.ctx.cfg.library_map.get(self.ctx.resolve(name)) or self.ctx.cfg.library_map.get(name)
        if entry and not self.lookup(root):
            return RE(entry["rust"], _returns(self, entry))
        base = self.expr(node.value)
        model = self.ctx.model_by_rust(base.ty.name)
        if model:
            info = next((f for f in model.fields.values() if f.py_name == node.attr), None)
            if info:
                return RE(f"{base.paren()}.{info.rust}", info.ty, place=True)
        raise Unsupported("PY2RS029", f"attribute .{node.attr} of {base.ty.rust()}", node)

    # -- operators ------------------------------------------------------------------------
    def expr_UnaryOp(self, node: ast.UnaryOp) -> RE:
        if isinstance(node.op, ast.Not):
            return RE(f"!{self.cond(node.operand).paren()}", BOOL, atom=False)
        e = self.val(self.expr(node.operand))
        if isinstance(node.op, ast.USub) and e.ty in (INT, FLOAT):
            lit = ("int" if e.ty == INT else "float", -e.lit[1]) if e.lit else None  # type: ignore[operator]
            return RE(f"-{e.paren()}", e.ty, atom=False, lit=lit)
        if isinstance(node.op, ast.UAdd) and e.ty in (INT, FLOAT):
            return e
        if isinstance(node.op, ast.Invert) and e.ty == INT:
            return RE(f"!{e.paren()}", INT, atom=False)
        raise Unsupported("PY2RS038", f"unary operator on {e.ty.rust()}", node)

    def numeric(self, a: RE, b: RE) -> tuple[RE, RE, RType]:
        a, b = self.val(a), self.val(b)
        if FLOAT in (a.ty, b.ty) and {a.ty, b.ty} <= {INT, FLOAT}:
            return self.coerce(a, FLOAT), self.coerce(b, FLOAT), FLOAT
        return a, b, a.ty if a.ty == b.ty else UNKNOWN

    def expr_BinOp(self, node: ast.BinOp) -> RE:
        a, b = self.expr(node.left), self.expr(node.right)
        op = type(node.op)
        special = self._seq_op(node, op, a, b)
        if special:
            return special
        a, b, ty = self.numeric(a, b)
        both_nonneg = a.nonneg and b.nonneg
        if op in ARITH:
            known = ty in (INT, FLOAT) or ty.unknown
            if not known:
                raise Unsupported("PY2RS038", f"operator on {a.ty.rust()} and {b.ty.rust()}", node)
            return RE(f"{a.paren()} {ARITH[op]} {b.paren()}", ty, atom=False, nonneg=both_nonneg and op is not ast.Sub)
        if ty not in (INT, FLOAT):
            raise Unsupported("PY2RS036", "arithmetic on operands of unknown type", node)
        if op is ast.Div:
            fa, fb = self.coerce(a, FLOAT), self.coerce(b, FLOAT)
            return RE(f"{fa.paren()} / {fb.paren()}", FLOAT, atom=False)
        if op in (ast.FloorDiv, ast.Mod):
            return self._floor_op(op, a, b, ty, both_nonneg)
        if op is ast.Pow:
            return self._pow(a, b, ty, node)
        if op in BITS and ty == INT:
            return RE(f"{a.paren()} {BITS[op]} {b.paren()}", INT, atom=False)
        raise Unsupported("PY2RS038", f"operator {op.__name__}", node)

    def _floor_op(self, op: type, a: RE, b: RE, ty: RType, nonneg: bool) -> RE:
        sym = "/" if op is ast.FloorDiv else "%"
        if ty == FLOAT:
            fn = "floordiv_f" if op is ast.FloorDiv else "floormod_f"
            return RE(f"py::{fn}({a.code}, {b.code})", FLOAT)
        if nonneg and b.lit and b.lit[1] != 0:
            return RE(f"{a.paren()} {sym} {b.paren()}", INT, atom=False, nonneg=True)
        fn = "floordiv" if op is ast.FloorDiv else "floormod"
        return RE(f"py::{fn}({a.code}, {b.code})", INT)

    def _pow(self, a: RE, b: RE, ty: RType, node: ast.AST) -> RE:
        if ty == FLOAT:
            return RE(f"{a.paren()}.powf({b.code})", FLOAT)
        if b.lit and b.lit[1] >= 0:  # type: ignore[operator]
            return RE(f"{a.paren()}.pow({b.code})", INT, nonneg=a.nonneg)
        if b.nonneg:
            return RE(f"{a.paren()}.pow({b.paren()} as u32)", INT)
        raise Unsupported("PY2RS038", "integer ** with a possibly negative exponent", node)

    def _seq_op(self, node: ast.BinOp, op: type, a: RE, b: RE) -> RE | None:
        if op is ast.Add and a.ty == STR and b.ty == STR:
            return RE(f'format!("{{}}{{}}", {a.code}, {b.code})', STR)
        if op is ast.Add and a.ty.name == "Vec" and a.ty == b.ty:
            return RE(f"[{self.own(a).code}, {self.own(b).code}].concat()", a.ty)
        if op is ast.Mult:
            if b.ty.name in ("String", "Vec") and a.ty == INT:
                a, b = b, a
            if b.ty == INT and a.ty == STR:
                return RE(f"{a.paren()}.repeat({_count(self.val(b))})", STR)
            if b.ty == INT and isinstance(node.left, ast.List) and len(node.left.elts) == 1:
                first = self.own(self.expr(node.left.elts[0]))
                return RE(f"vec![{first.code}; {_count(self.val(b))}]", T("Vec", first.ty))
            if b.ty == INT and a.ty.name == "Vec":
                return RE(f"std::iter::repeat_n({self.own(a).code}, {_count(self.val(b))}).flatten().collect::<Vec<_>>()", a.ty)
        return None

    # -- boolean logic and comparisons ----------------------------------------------------
    def cond(self, node: ast.expr) -> RE:
        """`node` as a Rust bool expression, applying Python truthiness to each operand."""
        if isinstance(node, ast.BoolOp):
            sym = " && " if isinstance(node.op, ast.And) else " || "
            parts = [self.cond(v).paren() for v in node.values]
            return RE(sym.join(parts), BOOL, atom=False)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return RE(f"!{self.cond(node.operand).paren()}", BOOL, atom=False)
        return self.truthy(self.expr(node), node)

    def expr_BoolOp(self, node: ast.BoolOp) -> RE:
        vals = [self.expr(v) for v in node.values]
        if all(v.ty == BOOL for v in vals):
            return self.cond(node)
        if isinstance(node.op, ast.Or) and len(vals) == 2:
            return self._or_value(node, vals[0], vals[1])
        raise Unsupported("PY2RS036", "and/or on non-bool operands", node)

    def _or_value(self, node: ast.BoolOp, a: RE, b: RE) -> RE:
        ty = unify(a.ty, b.ty)
        if a.ty.name == "Option":
            inner = arg(a.ty)
            probe = RE("v", inner, ref="&")
            keep = self.truthy(probe, node).code
            filtered = f"{self.own(a).paren()}.filter(|v| {keep})"
            if b.ty.name == "Option":
                return RE(f"{filtered}.or({self.own(b).code})", ty)
            return RE(f"{filtered}.unwrap_or({self.coerce(b, inner).code})", inner)
        if a.ty == STR and b.ty == STR:
            return RE(f"{{ let t = {self.own(a).code}; if t.is_empty() {{ {self.own(b).code} }} else {{ t }} }}", STR)
        raise Unsupported("PY2RS036", "`or` on these operand types", node)

    def expr_Compare(self, node: ast.Compare) -> RE:
        operands = [node.left, *node.comparators]
        parts = []
        for i, op in enumerate(node.ops):
            if i and not isinstance(operands[i], SIMPLE_NODES):
                raise Unsupported("PY2RS038", "chained comparison with a computed middle operand", node)
            parts.append(self._compare(node, op, operands[i], operands[i + 1]))
        return RE(" && ".join(parts if len(parts) == 1 else [f"({p})" for p in parts]), BOOL, atom=False)

    def _compare(self, node: ast.AST, op: ast.cmpop, a_node: ast.expr, b_node: ast.expr) -> str:
        if isinstance(op, (ast.In, ast.NotIn)):
            text = self._contains(self.expr(a_node), b_node, node)
            return f"!({text})" if isinstance(op, ast.NotIn) else text
        a, b = self.expr(a_node), self.expr(b_node)
        is_none = [x for x in (a, b) if x.lit and x.lit[0] == "none"]
        if is_none and isinstance(op, (ast.Is, ast.IsNot, ast.Eq, ast.NotEq)):
            other = b if a is is_none[0] else a
            negate = isinstance(op, (ast.IsNot, ast.NotEq))
            if other.ty.name != "Option":
                return "true" if negate else "false"
            return f"{other.paren()}.{'is_some' if negate else 'is_none'}()"
        sym = CMP.get(type(op))
        if sym is None:
            raise Unsupported("PY2RS038", f"comparison {type(op).__name__}", node)
        return self._cmp_code(a, sym, b)

    def _cmp_code(self, a: RE, sym: str, b: RE) -> str:
        lit_enums = self.ctx.lit_enums
        if a.ty.name == "Option" and b.ty.name != "Option":
            b = self.coerce(b, a.ty)
        elif b.ty.name == "Option" and a.ty.name != "Option":
            a = self.coerce(a, b.ty)
        elif b.ty.name in lit_enums:
            a = self.coerce(a, b.ty)
        elif a.ty.name in lit_enums:
            b = self.coerce(b, a.ty)
        elif a.ty == STR and b.ty == STR:
            return f"{self.as_str(a)} {sym} {self.as_str(b)}"
        else:
            a, b, _ = self.numeric(a, b)
        return f"{_cmp_operand(a)} {sym} {_cmp_operand(b)}"

    def _contains(self, item: RE, box: ast.expr, node: ast.AST) -> str:
        if isinstance(box, (ast.Tuple, ast.List, ast.Set)) and box.elts and all(
            isinstance(e, ast.Constant) and isinstance(e.value, (str, int)) and not isinstance(e.value, bool)
            for e in box.elts
        ):
            pats = " | ".join(self.expr(e).code for e in box.elts)  # type: ignore[arg-type]
            subject = self.as_str(item) if item.ty == STR else self.val(item).code
            if item.ty in (STR, INT):
                return f"matches!({subject}, {pats})"
        c = self.expr(box)
        name = c.ty.name
        if name == "HashMap":
            return f"{c.paren()}.contains_key({self.ref_of(item)})"
        if name == "HashSet":
            return f"{c.paren()}.contains({self.ref_of(item)})"
        if name == "String" and item.ty == STR:
            return f"{c.paren()}.contains({self.ref_of(item)})"
        if name == "Vec":
            return f"{c.paren()}.iter().any(|e| *e == {self.val(item).paren()})"
        raise Unsupported("PY2RS038", f"`in` on {c.ty.rust()}", node)

    def expr_IfExp(self, node: ast.IfExp) -> RE:
        test, a, b = self.cond(node.test), self.expr(node.body), self.expr(node.orelse)
        ty = unify(a.ty, b.ty)
        a, b = self.coerce(a, ty), self.coerce(b, ty)
        return RE(f"if {test.code} {{ {a.code} }} else {{ {b.code} }}", ty, atom=False)

    # -- containers, subscripts -----------------------------------------------------------
    def _elements(self, nodes: list[ast.expr]) -> tuple[list[RE], RType]:
        items = [self.expr(n) if not isinstance(n, ast.Starred) else self._star(n) for n in nodes]
        ty = UNKNOWN
        for it in items:
            ty = unify(ty, it.ty)
        return [self.coerce(i, ty) for i in items], ty

    def _star(self, node: ast.Starred) -> RE:
        raise Unsupported("PY2RS034", "starred expression in a literal", node)

    def expr_List(self, node: ast.List) -> RE:
        items, ty = self._elements(node.elts)
        code = f"vec![{', '.join(i.code for i in items)}]" if items else "Vec::new()"
        return RE(code, T("Vec", ty))

    def expr_Tuple(self, node: ast.Tuple) -> RE:
        items = [self.own(self.expr(n)) for n in node.elts]
        code = f"({items[0].code},)" if len(items) == 1 else f"({', '.join(i.code for i in items)})"
        return RE(code if items else "()", T("tuple", *(i.ty for i in items)) if items else UNIT)

    def expr_Set(self, node: ast.Set) -> RE:
        items, ty = self._elements(node.elts)
        return RE(f"HashSet::from([{', '.join(i.code for i in items)}])", T("HashSet", ty))

    def expr_Dict(self, node: ast.Dict) -> RE:
        if any(k is None for k in node.keys):
            raise Unsupported("PY2RS034", "dict unpacking **x in a literal", node)
        keys, kt = self._elements([k for k in node.keys if k is not None])
        vals, vt = self._elements(node.values)
        if not keys:
            return RE("HashMap::new()", T("HashMap", UNKNOWN, UNKNOWN))
        pairs = ", ".join(f"({k.code}, {v.code})" for k, v in zip(keys, vals))
        return RE(f"HashMap::from([{pairs}])", T("HashMap", kt, vt))

    def expr_Subscript(self, node: ast.Subscript) -> RE:
        base = self.expr(node.value)
        if isinstance(node.slice, ast.Slice):
            return self._slice(node, base, node.slice)
        index = self.expr(node.slice)
        name = base.ty.name
        if name == "HashMap":
            return RE(f"{base.paren()}[{self.ref_of(index)}]", arg(base.ty, 1), place=True)
        i = self.val(index)
        if i.ty != INT and not i.ty.unknown:
            raise Unsupported("PY2RS038", f"subscript with a {i.ty.rust()} index", node)
        if name == "Vec":
            pos = i.code if i.lit and i.lit[1] >= 0 else f"py::idx({i.code}, {base.paren()}.len())"  # type: ignore[operator]
            return RE(f"{base.paren()}[{pos}]", arg(base.ty), place=True)
        if name == "String":
            return RE(f"py::str_index({self.ref_of(base)}, {i.code})", STR)
        if name == "tuple" and i.lit and 0 <= i.lit[1] < len(base.ty.args):  # type: ignore[operator]
            return RE(f"{base.paren()}.{i.lit[1]}", base.ty.args[i.lit[1]], place=True)  # type: ignore[index]
        raise Unsupported("PY2RS019", f"subscript on a value of type {base.ty.rust()}", node)

    def _slice(self, node: ast.Subscript, base: RE, sl: ast.Slice) -> RE:
        if base.ty.name not in ("String", "Vec"):
            raise Unsupported("PY2RS023", f"slice of {base.ty.rust()}", node)
        step = self.expr(sl.step) if sl.step else None
        if step is not None and step.lit != ("int", 1):
            if step.lit == ("int", -1) and not sl.lower and not sl.upper:
                rev = ".chars().rev().collect::<String>()" if base.ty == STR else ".iter().rev().cloned().collect::<Vec<_>>()"
                return RE(f"{base.paren()}{rev}", base.ty)
            raise Unsupported("PY2RS023", "slice step other than 1 or a full reverse", node)

        def bound(part: ast.expr | None) -> str:
            return f"Some({self.val(self.expr(part)).code})" if part else "None"

        fn = "str_slice" if base.ty == STR else "list_slice"
        return RE(f"py::{fn}({self.ref_of(base)}, {bound(sl.lower)}, {bound(sl.upper)})", base.ty)

    # -- strings, lambdas, comprehensions -------------------------------------------------
    def expr_JoinedStr(self, node: ast.JoinedStr) -> RE:
        return fstrings.joined(self, node)

    def expr_Lambda(self, node: ast.Lambda, param_types: list[RType] | None = None) -> RE:
        a = node.args
        if a.vararg or a.kwarg or a.kwonlyargs or a.defaults:
            raise Unsupported("PY2RS015", "lambda with defaults or variadic parameters", node)
        self.push()
        names = []
        for i, p in enumerate(a.posonlyargs + a.args):
            ty = param_types[i] if param_types and i < len(param_types) else UNKNOWN
            names.append(self.declare(p.arg, ty).rust)
        body = self.own(self.expr(node.body))
        self.pop()
        return RE(f"|{', '.join(names)}| {body.code}", T("Fn"), atom=False)

    def bind_target(self, target: ast.expr, ty: RType) -> str:
        """Declare the names bound by a for/comprehension target; return the Rust pattern."""
        if isinstance(target, ast.Name):
            return "_" if target.id == "_" else self.declare(target.id, ty).rust
        if isinstance(target, ast.Tuple) and not any(isinstance(e, ast.Starred) for e in target.elts):
            kids = [ty.args[i] if ty.name == "tuple" and i < len(ty.args) else UNKNOWN for i in range(len(target.elts))]
            return "(" + ", ".join(self.bind_target(e, k) for e, k in zip(target.elts, kids)) + ")"
        raise Unsupported("PY2RS035", "unsupported loop target", target)

    def _comp(self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp, kind: str) -> RE:
        if any(g.is_async for g in node.generators):
            raise Unsupported("PY2RS011", "async comprehension", node)
        self.push()
        try:
            if len(node.generators) == 1:
                return self._comp_chain(node, kind)
            return self._comp_loops(node, kind)
        finally:
            self.pop()

    def _comp_elt(self, node: ast.AST) -> tuple[str, RType]:
        if isinstance(node, ast.DictComp):
            k, v = self.own(self.expr(node.key)), self.own(self.expr(node.value))
            return f"({k.code}, {v.code})", T("tuple", k.ty, v.ty)
        e = self.own(self.expr(node.elt))  # type: ignore[attr-defined]
        return e.code, e.ty

    def _comp_chain(self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp, kind: str) -> RE:
        gen = node.generators[0]
        it = self.as_iter(self.expr(gen.iter), gen.iter)
        pat = self.bind_target(gen.target, arg(it.ty))
        conds = " && ".join(self.cond(c).paren() for c in gen.ifs)
        elt, ety = self._comp_elt(node)
        if conds:
            chain = f"{it.code}.filter_map(|{pat}| if {conds} {{ Some({elt}) }} else {{ None }})"
        else:
            chain = f"{it.code}.map(|{pat}| {elt})"
        return self._collect(chain, ety, kind)

    def _collect(self, chain: str, ety: RType, kind: str) -> RE:
        if kind == "gen":
            return RE(chain, T("Iter", ety))
        ty = {"list": T("Vec", ety), "set": T("HashSet", ety)}.get(kind) or T("HashMap", arg(ety, 0), arg(ety, 1))
        return RE(f"{chain}.collect::<{ty.rust()}>()", ty)

    def _comp_loops(self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp, kind: str) -> RE:
        """Several `for` clauses: nested loops filling a collection inside a block expression."""
        heads: list[str] = []
        for gen in node.generators:
            it = self.as_iter(self.expr(gen.iter), gen.iter)
            heads.append(f"for {self.bind_target(gen.target, arg(it.ty))} in {it.code} {{")
            heads += [f"if {self.cond(c).code} {{" for c in gen.ifs]
        elt, ety = self._comp_elt(node)
        ty = _loop_type(kind, ety)
        add = {"set": f"out.insert({elt});", "dict": f"out.insert{elt};"}.get(kind, f"out.push({elt});")
        lines = [f"let mut out: {ty.rust()} = {ty.name}::new();", *heads, add, *["}"] * len(heads)]
        lines.append("out.into_iter()" if kind == "gen" else "out")
        return RE("{\n" + "\n".join(lines) + "\n}", T("Iter", ety) if kind == "gen" else ty, atom=False)

    def expr_ListComp(self, node: ast.ListComp) -> RE:
        return self._comp(node, "list")

    def expr_SetComp(self, node: ast.SetComp) -> RE:
        return self._comp(node, "set")

    def expr_DictComp(self, node: ast.DictComp) -> RE:
        return self._comp(node, "dict")

    def expr_GeneratorExp(self, node: ast.GeneratorExp) -> RE:
        return self._comp(node, "gen")

    def expr_NamedExpr(self, node: ast.NamedExpr) -> RE:
        raise Unsupported("PY2RS021", "walrus (:=) inside an expression that cannot be hoisted", node)

    def expr_Await(self, node: ast.Await) -> RE:
        raise Unsupported("PY2RS011", "await", node)

    def expr_Yield(self, node: ast.Yield) -> RE:
        raise Unsupported("PY2RS027", "yield", node)

    expr_YieldFrom = expr_Yield


def _loop_type(kind: str, ety: RType) -> RType:
    if kind == "set":
        return T("HashSet", ety)
    if kind == "dict":
        return T("HashMap", arg(ety, 0), arg(ety, 1))
    return T("Vec", ety)


def _cmp_operand(e: RE) -> str:
    if e.ref and not e.ty.unknown and e.ty.name != "String":
        return f"*{e.paren()}"
    return e.paren()


def _count(e: RE) -> str:
    return f"{e.code} as usize" if e.nonneg else f"{e.paren()}.max(0) as usize"


def _float_literal(v: float) -> str:
    if v != v:
        return "f64::NAN"
    if v in (float("inf"), float("-inf")):
        return "f64::INFINITY" if v > 0 else "f64::NEG_INFINITY"
    text = repr(v)
    return text if any(c in text for c in ".e") else text + ".0"


def _returns(lw: Lowerer, entry: dict[str, str]) -> RType:
    kinds = {"int": INT, "float": FLOAT, "str": STR, "bool": BOOL}
    return kinds.get(entry.get("returns", ""), UNKNOWN)
