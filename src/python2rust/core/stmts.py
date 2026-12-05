"""Statement lowering: ast.stmt -> Rust statement lines. A failing statement becomes a todo!()."""

from __future__ import annotations

import ast
import re

from . import fstrings
from .calls import CallLowerer
from .diagnostics import rust_escape
from .emit import indent
from .lowerer import Unsupported, Var, local_name
from .names import camel
from .rtypes import BOOL, FLOAT, INT, STR, UNIT, UNKNOWN, RE, RType, T, arg, unify
from .walrus import hoist_walrus

STRUCT_LITERAL = re.compile(r"[A-Za-z_]\w*\s*\{\s*\w+\s*:")
ARITH_SYM = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*"}
# Statements that map to a dedicated TODO code instead of the generic "unsupported statement".
STMT_CODES = {
    "Raise": ("PY2RS024", "raise"),
    "Try": ("PY2RS012", "try/except"),
    "TryStar": ("PY2RS012", "try/except*"),
    "With": ("PY2RS025", "with"),
    "AsyncWith": ("PY2RS025", "async with"),
    "AsyncFor": ("PY2RS011", "async for"),
    "FunctionDef": ("PY2RS026", "nested function"),
    "AsyncFunctionDef": ("PY2RS026", "nested async function"),
    "ClassDef": ("PY2RS026", "nested class"),
    "Global": ("PY2RS028", "global"),
    "Nonlocal": ("PY2RS028", "nonlocal"),
    "Import": ("PY2RS010", "import inside a function"),
    "ImportFrom": ("PY2RS010", "import inside a function"),
}


def header(code: str) -> str:
    """Struct literals are not allowed bare in an `if`/`while`/`for`/`match` head."""
    return f"({code})" if STRUCT_LITERAL.search(code) else code


class StmtLowerer(CallLowerer):
    def __init__(self, *a, **kw) -> None:  # noqa: ANN002, ANN003
        super().__init__(*a, **kw)
        self.hoisted: dict[str, Var] = {}
        self.leaky: set[str] = set()
        self._tmp = 0

    # -- blocks ---------------------------------------------------------------------------
    def block(self, stmts: list[ast.stmt], tail: bool = False, after: int = 0) -> list[str]:
        lines: list[str] = []
        prev = after
        for i, s in enumerate(stmts):
            lines += self.ctx.take_comments(prev, s.lineno)
            prev = s.end_lineno or s.lineno
            depth = len(self.frames)
            try:
                lines += self.stmt(s, tail and i == len(stmts) - 1)
            except Unsupported as exc:
                del self.frames[depth:]
                lines += self._failed(s, exc.code, exc.construct, exc.node, exc.hint)
            except Exception as exc:  # noqa: BLE001 - never lose the whole file to one statement
                del self.frames[depth:]
                lines += self._failed(s, "PY2RS002", f"{type(exc).__name__}: {exc}"[:120], s, None)
        return lines

    def _failed(self, s: ast.stmt, code: str, construct: str, node: ast.AST | None, hint: str | None) -> list[str]:
        marker = self.ctx.col.todo(code, node or s, construct, hint=hint)
        text = f'todo!("{rust_escape(marker)}")'
        targets = s.targets if isinstance(s, ast.Assign) else [s.target] if isinstance(s, (ast.AnnAssign, ast.AugAssign)) else []
        names = [t.id for t in targets if isinstance(t, ast.Name)]
        if len(names) == 1 and len(targets) == 1 and not isinstance(s, ast.AugAssign):
            var = self.lookup(names[0])
            if var:
                return [f"{var.rust} = {text};"]
            mut = "mut " if names[0] in self.mutated else ""
            self.declare(names[0], UNKNOWN)
            return [f"let {mut}{local_name(names[0])} = {text};"]
        return [f"{text};"]

    def stmt(self, s: ast.stmt, tail: bool) -> list[str]:
        name = type(s).__name__
        if name in STMT_CODES:
            code, what = STMT_CODES[name]
            raise Unsupported(code, what, s)
        handler = getattr(self, f"st_{name}", None)
        if handler is None:
            raise Unsupported("PY2RS003", f"{name} statement", s)
        return handler(s, tail) if name == "Return" else handler(s)

    def scoped(self, stmts: list[ast.stmt], after: int) -> list[str]:
        self.push()
        try:
            return indent(self.block(stmts, after=after))
        finally:
            self.pop()

    def _tmp_name(self) -> str:
        self._tmp += 1
        return f"tmp{self._tmp}"

    # -- simple statements ----------------------------------------------------------------
    def st_Pass(self, s: ast.Pass) -> list[str]:
        return []

    def st_Break(self, s: ast.Break) -> list[str]:
        return ["break;"]

    def st_Continue(self, s: ast.Continue) -> list[str]:
        return ["continue;"]

    def st_Expr(self, s: ast.Expr) -> list[str]:
        if isinstance(s.value, ast.Constant):
            return []
        return [f"{self.expr(s.value).code};"]

    def st_Return(self, s: ast.Return, tail: bool = False) -> list[str]:
        if s.value is None or (isinstance(s.value, ast.Constant) and s.value.value is None and self.ret == UNIT):
            return [] if tail else ["return;"]
        if self.ret == UNIT:
            raise Unsupported("PY2RS038", "return with a value in a function returning None", s)
        code = self.coerce(self.expr(s.value), self.ret).code
        return [code] if tail else [f"return {code};"]

    def st_Assert(self, s: ast.Assert) -> list[str]:
        cond = self.cond(s.test).code
        if s.msg is None:
            return [f"assert!({cond});"]
        return [f'assert!({cond}, "{{}}", {fstrings.display(self, self.expr(s.msg), s)});']

    def st_Delete(self, s: ast.Delete) -> list[str]:
        lines = []
        for t in s.targets:
            if not isinstance(t, ast.Subscript) or isinstance(t.slice, ast.Slice):
                raise Unsupported("PY2RS003", "del of anything but d[k] / xs[i]", s)
            base, key = self.expr(t.value), self.expr(t.slice)
            if base.ty.name == "HashMap":
                lines.append(f"{base.paren()}.remove({self.ref_of(key)});")
            elif base.ty.name == "Vec":
                lines.append(f"{base.paren()}.remove(py::idx({self.val(key).code}, {base.paren()}.len()));")
            else:
                raise Unsupported("PY2RS003", f"del on {base.ty.rust()}", s)
        return lines

    # -- assignment -----------------------------------------------------------------------
    def bind(self, name: str, e: RE, declared: RType | None = None) -> list[str]:
        """Bind or rebind local `name` to `e`."""
        var = self.lookup(name)
        if var is not None and var.ty.known and e.ty.known and declared is None and unify(var.ty, e.ty) != var.ty:
            var = None  # Python rebinding to another type: shadow with a new let
        if var is not None and declared is None:
            if not var.ty.known:
                var.ty = unify(var.ty, e.ty)
            return [f"{var.rust} = {self.coerce(e, var.ty).code};"]
        if name in self.hoist and name not in self.hoisted and declared is None:
            var = self.hoisted[name] = Var(local_name(name), e.ty)
            self.frames[0][name] = var
            return [f"{var.rust} = {self.own(e).code};"]
        ty = declared or e.ty
        value = self.coerce(e, ty)
        new = self.declare(name, ty)
        mut = "mut " if name in self.mutated else ""
        note = f": {ty.rust()}" if ty.name != "?" else ""
        return [f"let {mut}{new.rust}{note} = {value.code};"]

    def assign_to(self, target: ast.expr, e: RE) -> list[str]:
        if isinstance(target, ast.Name):
            return self.bind(target.id, e)
        if isinstance(target, ast.Subscript) and not isinstance(target.slice, ast.Slice):
            base = self.expr(target.value)
            if base.ty.name == "HashMap":
                key, value = self.coerce(self.expr(target.slice), arg(base.ty, 0)), self.coerce(e, arg(base.ty, 1))
                self._refine(target.value, T("HashMap", key.ty, value.ty))
                return [f"{base.paren()}.insert({key.code}, {value.code});"]
        if isinstance(target, (ast.Subscript, ast.Attribute)):
            lhs = self.expr(target)
            return [f"{lhs.code} = {self.coerce(e, lhs.ty).code};"]
        raise Unsupported("PY2RS003", f"assignment to {type(target).__name__}", target)

    def st_Assign(self, s: ast.Assign) -> list[str]:
        value = self.expr(s.value)
        lines: list[str] = []
        for i, target in enumerate(s.targets):
            e = value if i == 0 else RE(self.own(value).code, value.ty, place=True)
            if isinstance(target, (ast.Tuple, ast.List)):
                lines += self._unpack(target, e, s)
            else:
                lines += self.assign_to(target, e)
        return lines

    def _unpack(self, target: ast.Tuple | ast.List, e: RE, s: ast.stmt) -> list[str]:
        if any(isinstance(x, ast.Starred) for x in target.elts):
            raise Unsupported("PY2RS003", "starred unpacking target", s)
        if e.ty.name != "tuple" or len(e.ty.args) != len(target.elts):
            raise Unsupported("PY2RS019", f"unpacking a value of type {e.ty.rust()}", s)
        names = [x for x in target.elts if isinstance(x, ast.Name)]
        if len(names) == len(target.elts) and all(
            not self.lookup(n.id) and n.id not in self.hoist for n in names
        ):
            parts = [("mut " if n.id in self.mutated else "") + self.declare(n.id, t).rust for n, t in zip(names, e.ty.args)]
            return [f"let ({', '.join(parts)}) = {self.own(e).code};"]
        temps = [self._tmp_name() for _ in target.elts]
        lines = [f"let ({', '.join(temps)}) = {self.own(e).code};"]
        for x, tmp, ty in zip(target.elts, temps, e.ty.args):
            lines += self.assign_to(x, RE(tmp, ty))
        return lines

    def st_AnnAssign(self, s: ast.AnnAssign) -> list[str]:
        if not isinstance(s.target, ast.Name):
            raise Unsupported("PY2RS003", "annotated assignment to an attribute", s)
        name = s.target.id
        ty = self.mapper.map(s.annotation, camel(name))
        if s.value is None:
            return [f"let {'mut ' if name in self.mutated else ''}{self.declare(name, ty).rust}: {ty.rust()};"]
        return self.bind(name, self.expr(s.value), declared=ty)

    def st_AugAssign(self, s: ast.AugAssign) -> list[str]:
        op, tgt = type(s.op), s.target
        rhs = self.expr(s.value)
        if isinstance(tgt, ast.Subscript) and not isinstance(tgt.slice, ast.Slice):
            base = self.expr(tgt.value)
            if base.ty.name == "HashMap" and op in ARITH_SYM and arg(base.ty, 1) in (INT, FLOAT):
                slot = f'*{base.paren()}.get_mut({self.ref_of(self.expr(tgt.slice))}).expect("KeyError")'
                return [f"{slot} {ARITH_SYM[op]}= {self.coerce(rhs, arg(base.ty, 1)).code};"]
        cur = self.expr(tgt)
        if cur.ty == STR and op is ast.Add and rhs.ty == STR:
            return [f"{cur.code}.push_str({self.as_str(rhs)});"]
        if cur.ty.name == "Vec" and op is ast.Add:
            return [f"{cur.code}.extend({self.as_iter(rhs, s).code});"]
        if op in ARITH_SYM and cur.ty in (INT, FLOAT) and rhs.ty in (INT, FLOAT) and (cur.ty == rhs.ty or cur.ty == FLOAT):
            return [f"{cur.code} {ARITH_SYM[op]}= {self.coerce(rhs, cur.ty).code};"]
        combined = ast.copy_location(ast.BinOp(left=tgt, op=s.op, right=s.value), s)
        return self.assign_to(tgt, self.expr(combined))

    # -- control flow ---------------------------------------------------------------------
    def _hoist(self, test: ast.expr, allowed: bool, s: ast.stmt) -> tuple[list[tuple[str, ast.expr]], ast.expr]:
        hoisted = hoist_walrus(test)
        if hoisted is None or (hoisted[0] and not allowed):
            raise Unsupported("PY2RS021", "walrus (:=) in a position that cannot be hoisted", s)
        return hoisted

    def _lets(self, binds: list[tuple[str, ast.expr]]) -> list[str]:
        return [line for name, value in binds for line in self.bind(name, self.expr(value))]

    def st_If(self, s: ast.If) -> list[str]:
        binds, test = self._hoist(s.test, True, s)
        return self._lets(binds) + self._if_chain(s, test)

    def _if_chain(self, s: ast.If, test: ast.expr) -> list[str]:
        lines = [f"if {header(self.cond(test).code)} {{", *self.scoped(s.body, s.lineno), "}"]
        if len(s.orelse) == 1 and isinstance(s.orelse[0], ast.If):
            nested = s.orelse[0]
            rest = self._if_chain(nested, self._hoist(nested.test, False, nested)[1])
            lines[-1] += " else " + rest[0]
            return lines + rest[1:]
        if s.orelse:
            lines[-1] = "} else {"
            lines += [*self.scoped(s.orelse, s.body[-1].end_lineno or s.lineno), "}"]
        return lines

    def st_While(self, s: ast.While) -> list[str]:
        if s.orelse:
            raise Unsupported("PY2RS003", "while/else", s)
        binds, test = self._hoist(s.test, True, s)
        if not binds:
            return [f"while {header(self.cond(test).code)} {{", *self.scoped(s.body, s.lineno), "}"]
        self.push()
        try:
            lets = self._lets(binds)
            guard = f"if !({self.cond(test).code}) {{ break; }}"
            body = self.block(s.body, after=s.lineno)
        finally:
            self.pop()
        return ["loop {", *indent([*lets, guard, *body]), "}"]

    def st_For(self, s: ast.For) -> list[str]:
        if s.orelse:
            raise Unsupported("PY2RS003", "for/else", s)
        if any(isinstance(n, ast.Name) and n.id in self.leaky for n in ast.walk(s.target)):
            raise Unsupported("PY2RS039", "loop variable used after the loop", s)
        it = self.as_iter(self.expr(s.iter), s.iter)
        self.push()
        try:
            pat = self.bind_target(s.target, arg(it.ty))
            body = indent(self.block(s.body, after=s.lineno))
        finally:
            self.pop()
        return [f"for {pat} in {header(it.code)} {{", *body, "}"]

    # -- match ----------------------------------------------------------------------------
    def st_Match(self, s: ast.Match) -> list[str]:
        subject = self.expr(s.subject)
        ty = subject.ty
        if ty == STR:
            head = self.as_str(subject)
        elif ty in (INT, BOOL) or ty.name in self.ctx.lit_enums or self.ctx.model_by_rust(ty.name) is None and any(
            e.rust == ty.name for e in self.ctx.enums.values()
        ):
            head = self.val(subject).code
        else:
            raise Unsupported("PY2RS020", f"match on a value of type {ty.rust()}", s)
        arms: list[str] = []
        catch_all = False
        for case in s.cases:
            self.push()
            try:
                pat = self._pattern(case.pattern, ty)
                guard = f" if {self.cond(case.guard).code}" if case.guard else ""
                body = indent(self.block(case.body, after=case.pattern.lineno))
            finally:
                self.pop()
            catch_all |= isinstance(case.pattern, ast.MatchAs) and case.pattern.pattern is None and not guard
            arms += [f"{pat}{guard} => {{", *body, "}"]
        if not catch_all:
            arms.append("_ => {}")
        return [f"match {head} {{", *indent(arms), "}"]

    def _pattern(self, p: ast.pattern, ty: RType) -> str:
        if isinstance(p, ast.MatchValue):
            lit = self.expr(p.value)
            if ty.name in self.ctx.lit_enums or ty.name in {e.rust for e in self.ctx.enums.values()}:
                lit = self.coerce(lit, ty)
            if lit.ty not in (STR, INT, BOOL) and lit.ty != ty:
                raise Unsupported("PY2RS020", f"value pattern of type {lit.ty.rust()}", p)
            return lit.code
        if isinstance(p, ast.MatchSingleton) and isinstance(p.value, bool):
            return "true" if p.value else "false"
        if isinstance(p, ast.MatchOr):
            return " | ".join(self._pattern(x, ty) for x in p.patterns)
        if isinstance(p, ast.MatchAs):
            inner = self._pattern(p.pattern, ty) if p.pattern else None
            if p.name is None:
                return inner or "_"
            bound = self.declare(p.name, ty).rust
            return f"{bound} @ {inner}" if inner else bound
        raise Unsupported("PY2RS020", f"{type(p).__name__} pattern", p)
