"""Statement lowering: ast.stmt -> IR statements. A failing statement becomes a todo!()."""

from __future__ import annotations

import ast

from ..emit.render import expr as expr_text
from ..frontend.names import camel, const_name
from ..frontend.walrus import hoist_walrus
from ..ir import nodes as ir
from ..ir.rtypes import (
    BOOL,
    FLOAT,
    INT,
    MAP,
    SET,
    STR,
    UNIT,
    UNKNOWN,
    VALUE,
    RType,
    T,
    arg,
    compatible,
    is_copy,
    is_ref,
    peel,
    unify,
)
from . import fstrings
from .calls import expect
from .exceptions import ExceptionLowerer
from .lowerer import NotFresh, Unsupported, Var, local_name

ARITH_SYM = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*"}
# Statements that map to a dedicated TODO code instead of the generic "unsupported statement".
STMT_CODES = {
    "TryStar": ("PY2RS012", "try/except*"),
    "AsyncFor": ("PY2RS011", "async for"),
    "FunctionDef": ("PY2RS026", "nested function"),
    "AsyncFunctionDef": ("PY2RS026", "nested async function"),
    "ClassDef": ("PY2RS026", "nested class"),
    "Global": ("PY2RS028", "global"),
    "Nonlocal": ("PY2RS028", "nonlocal"),
}
MUTABLE_TYPES = ("Vec", MAP, SET)


def _root(node: ast.expr) -> str | None:
    while isinstance(node, (ast.Subscript, ast.Attribute)):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def _keeps_non_null(body: list[ast.stmt], name: str, *, allow_terminal_reset: bool = True) -> bool:
    for index, stmt in enumerate(body):
        if (
            allow_terminal_reset
            and index == len(body) - 2
            and isinstance(body[-1], (ast.Break, ast.Continue))
            and isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
            and stmt.targets[0].id == name
            and isinstance(stmt.value, ast.Constant)
            and stmt.value.value is None
        ):
            continue  # No subsequent read on this path before the guard runs again.
        if isinstance(stmt, ast.If):
            nodes = ast.walk(stmt.test)
            if not (
                _keeps_non_null(stmt.body, name, allow_terminal_reset=allow_terminal_reset)
                and _keeps_non_null(stmt.orelse, name, allow_terminal_reset=allow_terminal_reset)
            ):
                return False
        else:
            nodes = ast.walk(stmt)
        for node in nodes:
            if (
                isinstance(node, ast.Name)
                and node.id == name
                and not isinstance(node.ctx, ast.Load)
            ):
                return False
            if isinstance(node, (ast.Lambda, ast.GeneratorExp, ast.Global, ast.Nonlocal)):
                return False
            if (
                isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar))
                and node.name == name
            ):
                return False
            if isinstance(node, ast.MatchMapping) and node.rest == name:
                return False
            if (
                isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name == name
            ):
                return False
            if isinstance(node, ast.alias) and (node.asname or node.name.split(".")[0]) in (
                name,
                "*",
            ):
                return False
    return True


def _keeps_non_null_attr(body: list[ast.stmt], obj_name: str, attr_name: str) -> bool:
    if not _keeps_non_null(body, obj_name, allow_terminal_reset=False):
        return False
    for stmt in body:
        for node in ast.walk(stmt):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == obj_name
                and node.attr == attr_name
                and not isinstance(node.ctx, ast.Load)
            ):
                return False
            if isinstance(node, ast.Call):
                if any(isinstance(a, ast.Name) and a.id == obj_name for a in node.args):
                    return False
                if any(
                    isinstance(k.value, ast.Name) and k.value.id == obj_name for k in node.keywords
                ):
                    return False
                if (
                    isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == obj_name
                ):
                    return False
    return True


class StmtLowerer(ExceptionLowerer):
    def __init__(self, *a, **kw) -> None:
        super().__init__(*a, **kw)
        self.hoisted: dict[str, Var] = {}
        self.leaky: set[str] = set()
        self.reassigned: set[str] = set()  # names bound more than once
        self._tmp = 0

    # -- blocks ---------------------------------------------------------------------------
    def block(self, stmts: list[ast.stmt], tail: bool = False, after: int = 0) -> list[ir.RStmt]:
        before_v, before_a = self.non_null, self.non_null_attrs
        try:
            return self._block(stmts, tail, after)
        finally:
            self.non_null = before_v
            self.non_null_attrs = before_a

    def _block(self, stmts: list[ast.stmt], tail: bool, after: int) -> list[ir.RStmt]:
        out: list[ir.RStmt] = []
        prev = after
        for i, s in enumerate(stmts):
            out += [
                ir.CommentS(c[3:], span=self.sp(s)) for c in self.ctx.take_comments(prev, s.lineno)
            ]
            prev = s.end_lineno or s.lineno
            depth = len(self.frames)
            try:
                made = self.stmt(s, tail and i == len(stmts) - 1)
            except Unsupported as exc:
                del self.frames[depth:]
                made = self._failed(s, exc.code, exc.construct, exc.node, exc.hint)
            except NotFresh:
                raise  # the whole body is lowered again with this local as a handle
            except Exception as exc:
                del self.frames[depth:]
                made = self._failed(s, "PY2RS002", f"{type(exc).__name__}: {exc}"[:120], s, None)
            for st in made:
                if st.span is None:
                    st.span = self.sp(s)
            out += made
            if isinstance(s, ast.Assign) and len(s.targets) == 1 and i + 1 < len(stmts):
                self._narrow_assignment(s.targets[0], made, stmts[i + 1 :])
        return out

    def _narrow_assignment(
        self, target: ast.expr, lowered: list[ir.RStmt], following: list[ast.stmt]
    ) -> None:
        if not isinstance(target, ast.Name):
            return
        match lowered:
            case [ir.Assign(lhs=ir.Var(ty=ty), rhs=ir.Call(func=ir.Path(path="Some")))]:
                var = self.lookup(target.id)
                if (
                    var is not None
                    and ty.name == "Option"
                    and arg(ty) in (STR, INT, FLOAT, BOOL)
                    and _keeps_non_null(following, target.id)
                ):
                    self.non_null = {**self.non_null, target.id: var}

    def _failed(
        self, s: ast.stmt, code: str, construct: str, node: ast.AST | None, hint: str | None
    ) -> list[ir.RStmt]:
        marker = self.ctx.col.todo(code, node or s, construct, hint=hint)
        todo = ir.TodoX(marker=marker)
        targets = (
            s.targets
            if isinstance(s, ast.Assign)
            else [s.target]
            if isinstance(s, ast.AnnAssign)
            else []
        )
        names = [t.id for t in targets if isinstance(t, ast.Name)]
        if len(names) == 1 and len(targets) == 1:
            var = self.lookup(names[0])
            if var:
                return [ir.Assign(self.var(var), todo)]
            decl_ty = UNKNOWN
            if isinstance(s, ast.AnnAssign):
                mapped = self.mapper.map(s.annotation, camel(names[0]))
                if mapped.known:
                    decl_ty = mapped
            var = self.declare(names[0], decl_ty)
            note = (
                var.ty
                if decl_ty.known and var.ty.name not in ("?", "Fn", "Iter", "Future")
                else None
            )
            return [ir.Let(ir.PVar(var.rust, names[0] in self.mutated), note, todo)]
        return [ir.TodoS(marker)]

    def stmt(self, s: ast.stmt, tail: bool) -> list[ir.RStmt]:
        name = type(s).__name__
        if name in STMT_CODES:
            code, what = STMT_CODES[name]
            raise Unsupported(code, what, s)
        handler = getattr(self, f"st_{name}", None)
        if handler is None:
            raise Unsupported("PY2RS003", f"{name} statement", s)
        return handler(s, tail) if name == "Return" else handler(s)

    def scoped(self, stmts: list[ast.stmt], after: int) -> list[ir.RStmt]:
        self.push()
        try:
            return self.block(stmts, after=after)
        finally:
            self.pop()

    def _tmp_name(self) -> str:
        self._tmp += 1
        return f"tmp{self._tmp}"

    # -- simple statements ----------------------------------------------------------------
    def _import(self, s: ast.Import | ast.ImportFrom) -> list[ir.RStmt]:
        """A function-local import is fine when the type system or the library map consumes it."""
        module = getattr(s, "module", None) or ""
        for a in s.names:
            full = f"{module}.{a.name}" if isinstance(s, ast.ImportFrom) else a.name
            mod, name = (module, a.name) if isinstance(s, ast.ImportFrom) else (a.name, "")
            if not self.ctx.import_consumed(mod, name):
                raise Unsupported("PY2RS010", f"import {full} inside a function", s)
            local = a.asname or (a.name if name else a.name.split(".")[0])
            self.ctx.imports.setdefault(local, full if name else mod)
        return []

    def st_Import(self, s: ast.Import) -> list[ir.RStmt]:
        return self._import(s)

    def st_ImportFrom(self, s: ast.ImportFrom) -> list[ir.RStmt]:
        return self._import(s)

    def st_Pass(self, s: ast.Pass) -> list[ir.RStmt]:
        return []

    def st_Break(self, s: ast.Break) -> list[ir.RStmt]:
        return [ir.Break()]

    def st_Continue(self, s: ast.Continue) -> list[ir.RStmt]:
        return [ir.Continue()]

    def _value_step(self, name: str) -> list[ir.RStmt]:
        """Where `py2rs_run` assigns a module value, or reaches the TODO stub that replaced it."""
        kind, payload, _ = self.ctx.value_steps[name]
        if kind == "stub":
            assert isinstance(payload, str)
            stub = ir.Call(func=ir.Path(path=f"py2rs_todo_{payload}"), args=[], ty=UNIT)
            return [ir.ExprS(stub)]
        assert isinstance(payload, tuple)
        value_ast, ty, local = payload  # ty: the cell's type
        value = self.coerce(self.expr(value_ast), ty)
        cell = ir.Ref(operand=ir.Path(path=const_name(name)))
        return [ir.ExprS(ir.rt("module_set_tl" if local else "module_set", cell, value, ty=UNIT))]

    def st_Expr(self, s: ast.Expr) -> list[ir.RStmt]:
        if isinstance(s.value, ast.Constant):
            return []
        v = s.value
        if (
            isinstance(v, ast.Call)
            and isinstance(v.func, ast.Name)
            and v.func.id == "__py2rs_value__"
        ):
            return self._value_step(ast.literal_eval(v.args[0]))
        res = self.expr(s.value)
        if isinstance(res, ir.Lit) and res.kind == "unit":
            return []
        return [ir.ExprS(res)]

    def st_Return(self, s: ast.Return, tail: bool = False) -> list[ir.RStmt]:
        if s.value is None or (
            isinstance(s.value, ast.Constant) and s.value.value is None and self.ret == UNIT
        ):
            if self.fallible:
                return [ir.Return(self._ok(ir.Lit(kind="unit")), tail)]
            return [] if tail else [ir.Return(None)]
        if self.ret == UNIT:
            raise Unsupported("PY2RS038", "return with a value in a function returning None", s)
        value = self.coerce(self.expr(s.value), self.ret)
        return [ir.Return(self._ok(value) if self.fallible else value, tail)]

    def _ok(self, value: ir.RExpr) -> ir.RExpr:
        return ir.Call(func=ir.Path(path="Ok"), args=[value])

    def st_Assert(self, s: ast.Assert) -> list[ir.RStmt]:
        found = self._narrowable(s.test, ast.IsNot) if s.msg is None else None
        if found is not None:  # the assert also narrows the type
            name, var = found
            inner = arg(var.ty)
            val_expr = self.var(var)
            value: ir.RExpr = (
                val_expr
                if is_copy(var.ty) and not is_ref(var.ty)
                else ir.CloneX(operand=val_expr, ty=var.ty)
            )
            checked = expect(value, f"AssertionError: {name} is not None", inner)
            narrowed = self.declare(name, inner)
            return [ir.Let(ir.PVar(narrowed.rust, name in self.mutated), None, checked)]
        args = [self.cond(s.test)]
        if s.msg is not None:
            args.append(fstrings.display(self, self.expr(s.msg), s))
        return [ir.ExprS(ir.Macro(name="assert", args=args, ty=UNIT))]

    def st_Delete(self, s: ast.Delete) -> list[ir.RStmt]:
        out: list[ir.RStmt] = []
        for t in s.targets:
            if not isinstance(t, ast.Subscript) or isinstance(t.slice, ast.Slice):
                raise Unsupported("PY2RS003", "del of anything but d[k] / xs[i]", s)
            base, key = self.expr(t.value), self.expr(t.slice)
            kind = peel(base.ty).name
            if kind == MAP:
                self.drift("PY2RS045", s, "del d[k] panics instead of raising KeyError")
                removed = ir.method(base, "shift_remove", self.ref_of(key))
                out.append(ir.ExprS(expect(removed, "KeyError", arg(base.ty, 1))))
            elif kind == "Vec":
                pos = ir.rt(
                    "idx", key, ir.method(ir.dup(base), "len", ty=T("usize")), ty=T("usize")
                )
                out.append(ir.ExprS(ir.method(base, "remove", pos)))
            else:
                raise Unsupported("PY2RS003", f"del on {peel(base.ty).rust()}", s)
        return out

    # -- assignment -----------------------------------------------------------------------
    def bind(self, name: str, e: ir.RExpr, declared: RType | None = None) -> list[ir.RStmt]:
        """Bind or rebind local `name` to `e`."""
        var, et = self.lookup(name), peel(e.ty)
        if var is not None and declared is None and not compatible(var.ty, et):
            var = None  # Python rebinding to another type: shadow with a new let
        if var is not None and declared is None:
            if not var.ty.known:
                merged = unify(peel(var.ty), et)
                var.ty = self.inner_ty(merged) if var.rust in self.plain else self.store_ty(merged)
            return [ir.Assign(self.var(var), self.coerce(e, var.ty))]
        if name in self.hoist and name not in self.hoisted and declared is None:
            hv = self.hoisted[name] = Var(local_name(name), self.store_ty(et))
            self.frames[0][name] = hv
            return [ir.Assign(self.var(hv), e)]
        ty = declared or et
        if name in self.plain_py and self.shared:
            plain = self._plain_let(name, e, declared)
            if plain is not None:
                return plain
        new = self.declare(name, ty)
        ty = self.store_ty(ty)
        note = (
            ty
            if ty.name not in ("?", "Fn", "Iter", "Future") and "impl " not in ty.rust()
            else None
        )
        is_mut = name in self.mutated or ty.name in (
            "postgres::Client",
            "sqlx::PgConnection",
            "sqlx::pool::PoolConnection<sqlx::Postgres>",
            "sqlx::Transaction<'_, sqlx::Postgres>",
        )
        return [ir.Let(ir.PVar(new.rust, is_mut), note, self.coerce(e, ty))]

    def _plain_let(self, name: str, e: ir.RExpr, declared: RType | None) -> list[ir.RStmt] | None:
        """`x = <fresh list/dict/instance>` for a local nobody else can hold: a plain value."""
        if not self.mutable_ty(peel(e.ty)):
            return None  # an int or str: nothing to devirtualise
        fresh = (
            isinstance(e, ir.Borrow)
            and isinstance(e.operand, ir.Call)
            and isinstance(e.operand.func, ir.Path)
            and e.operand.func.path == "rt::Shared::new"
        )
        if not fresh or name in self.hoist:
            raise NotFresh(name)  # an alias or a call result: keep the handle
        assert isinstance(e, ir.Borrow) and isinstance(e.operand, ir.Call)
        value = e.operand.args[0]
        ty = self.inner_ty(peel(declared) if declared is not None else peel(e.ty))
        var = self.declare(name, ty, plain=True)
        self.plain.add(var.rust)
        return [ir.Let(ir.PVar(var.rust, name in self.mutated), ty, self.coerce(value, ty))]

    def assign_to(self, target: ast.expr, e: ir.RExpr) -> list[ir.RStmt]:
        if isinstance(target, ast.Name):
            return self.bind(target.id, e)
        if isinstance(target, ast.Subscript) and not isinstance(target.slice, ast.Slice):
            base = self.expr(target.value)
            if peel(base.ty).name == MAP:
                key = self.coerce(self.expr(target.slice), arg(base.ty, 0))
                value = self.coerce(e, arg(base.ty, 1))
                self._refine(target.value, T(MAP, peel(key.ty), peel(value.ty)))
                return [ir.ExprS(ir.method(base, "insert", key, value))]
        if isinstance(target, ast.Attribute):
            self._frozen_check(target)
        if isinstance(target, (ast.Subscript, ast.Attribute)):
            pre, lhs = self._place(self._place_of(self.expr(target)))
            return [*pre, ir.Assign(lhs, self.coerce(e, lhs.ty))]
        raise Unsupported("PY2RS003", f"assignment to {type(target).__name__}", target)

    def _place_of(self, e: ir.RExpr) -> ir.RExpr:
        """The place a store goes to: a field or element holding a handle is assigned as a whole
        (`h.items = other`), not through the borrow of the object it holds."""
        if isinstance(e, ir.Borrow) and isinstance(e.operand, ir.Attr | ir.Index):
            return e.operand
        return e

    def _frozen_check(self, target: ast.Attribute) -> None:
        """Assigning to a field of a frozen model or dataclass raises in Python."""
        model = self.ctx.model_by_rust(peel(self.expr(target.value).ty).name)
        if model is not None and model.frozen:
            raise Unsupported(
                "PY2RS018", f"assignment to {target.attr} of a frozen {model.rust} raises", target
            )

    def _place(self, lhs: ir.RExpr) -> tuple[list[ir.RStmt], ir.RExpr]:
        """`xs[f(i)] = v` through a `&mut Vec` does not borrow-check; compute the index first."""
        if isinstance(lhs, ir.Call | ir.Method | ir.Template | ir.Question):
            raise Unsupported("PY2RS003", "assignment into JSON data or a computed value", None)
        if isinstance(lhs, ir.Index) and isinstance(lhs.index, ir.Call | ir.Question):
            name = self._tmp_name()
            let = ir.Let(ir.PVar(name), None, lhs.index)
            lhs.index = ir.Var(name=name, ty=T("usize"))
            return [let], lhs
        return [], lhs

    def _alias_check(self, targets: list[ast.expr], value: ast.expr, e: ir.RExpr) -> None:
        """`b = a` shares one list in Python; Rust clones it, so later mutation would diverge."""
        if self.shared or not isinstance(value, (ast.Name, ast.Attribute, ast.Subscript)):
            return  # with handles `b = a` shares the object, as in Python
        ty = peel(e.ty)
        if ty.name not in MUTABLE_TYPES and self.ctx.model_by_rust(ty.name) is None:
            return
        names = {_root(value)} | {t.id for t in targets if isinstance(t, ast.Name)}
        hit = names & self.container_mut
        if hit:
            raise Unsupported(
                "PY2RS040",
                f"aliasing of mutable {ty.rust()} ({sorted(n for n in hit if n)[0]} is mutated in place)",
                value,
            )

    def st_Assign(self, s: ast.Assign) -> list[ir.RStmt]:
        value = self.expr(s.value)
        self._alias_check(s.targets, s.value, value)
        out: list[ir.RStmt] = []
        handle: ir.RExpr | None = None
        if self.shared and len(s.targets) > 1 and isinstance(value, ir.Borrow):
            # `a = b = []`: one object, two names (not two evaluations)
            tmp = self._tmp_name()
            out.append(ir.Let(ir.PVar(tmp), None, value))
            handle = ir.Var(name=tmp, ty=value.operand.ty)
        for i, target in enumerate(s.targets):
            if handle is not None:
                e: ir.RExpr = ir.Borrow(operand=ir.dup(handle), ty=value.ty)
            else:
                e = value if i == 0 else ir.dup(value)
            out += (
                self._unpack(target, e, s)
                if isinstance(target, (ast.Tuple, ast.List))
                else self.assign_to(target, e)
            )
        return out

    def _unpack(self, target: ast.Tuple | ast.List, e: ir.RExpr, s: ast.stmt) -> list[ir.RStmt]:
        ty = peel(e.ty)
        if any(isinstance(x, ast.Starred) for x in target.elts):
            raise Unsupported("PY2RS003", "starred unpacking target", s)
        if ty.name != "tuple" or len(ty.args) != len(target.elts):
            raise Unsupported("PY2RS019", f"unpacking a value of type {ty.rust()}", s)
        names = [x for x in target.elts if isinstance(x, ast.Name)]
        if len(names) == len(target.elts) and all(
            not self.lookup(n.id) and n.id not in self.hoist for n in names
        ):
            pats = [
                ir.PVar(self.declare(n.id, t).rust, n.id in self.mutated)
                for n, t in zip(names, ty.args, strict=False)
            ]
            note = self.store_ty(ty) if ty.known else None
            return [ir.Let(ir.PTuple(list(pats)), note, e)]
        temps = [self._tmp_name() for _ in target.elts]
        out: list[ir.RStmt] = [ir.Let(ir.PTuple([ir.PVar(t) for t in temps]), None, e)]
        for x, tmp, t in zip(target.elts, temps, ty.args, strict=False):
            out += self.assign_to(x, ir.Var(name=tmp, ty=t))
        return out

    def st_AnnAssign(self, s: ast.AnnAssign) -> list[ir.RStmt]:
        if isinstance(s.target, ast.Attribute) and s.value is not None:
            return self.assign_to(s.target, self.expr(s.value))
        if not isinstance(s.target, ast.Name):
            raise Unsupported("PY2RS003", "annotated assignment to an attribute", s)
        name = s.target.id
        ty = self.mapper.map(s.annotation, camel(name))
        if s.value is None:
            return [ir.Let(ir.PVar(self.declare(name, ty).rust, name in self.mutated), ty, None)]
        return self.bind(name, self.expr(s.value), declared=ty)

    def st_AugAssign(self, s: ast.AugAssign) -> list[ir.RStmt]:
        op, tgt = type(s.op), s.target
        rhs = self.expr(s.value)
        if isinstance(tgt, ast.Subscript) and not isinstance(tgt.slice, ast.Slice):
            base = self.expr(tgt.value)
            if peel(base.ty).name == MAP and op in ARITH_SYM and arg(base.ty, 1) in (INT, FLOAT):
                got = expect(
                    ir.method(base, "get_mut", self.ref_of(self.expr(tgt.slice))),
                    "KeyError",
                    arg(base.ty, 1),
                )
                slot, value = (
                    ir.Deref(operand=got, ty=arg(base.ty, 1)),
                    self.coerce(rhs, arg(base.ty, 1)),
                )
                if arg(base.ty, 1) == INT and self.ctx.cfg.int_overflow != "native":
                    return [ir.Assign(slot, self.int_op(ARITH_SYM[op], ir.dup(slot), value, s))]
                return [ir.Assign(slot, value, f"{ARITH_SYM[op]}=")]
        if isinstance(tgt, ast.Attribute):
            self._frozen_check(tgt)
        pre, cur = self._place(self._place_of(self.expr(tgt)))
        tc, tr = peel(cur.ty), peel(rhs.ty)
        if pre:
            return [*pre, *self._aug(s, op, tgt, cur, tc, tr, rhs)]
        return self._aug(s, op, tgt, cur, tc, tr, rhs)

    def _aug(
        self,
        s: ast.AugAssign,
        op: type,
        tgt: ast.expr,
        cur: ir.RExpr,
        tc: RType,
        tr: RType,
        rhs: ir.RExpr,
    ) -> list[ir.RStmt]:
        if tc == STR and op is ast.Add and tr == STR:
            return [ir.ExprS(ir.method(cur, "push_str", self.as_str(rhs)))]
        if tc.name == "Vec" and op is ast.Add:
            return [ir.ExprS(ir.method(cur, "extend", self.as_iter(rhs, s)))]
        if op in ARITH_SYM and tc in (INT, FLOAT) and tr in (INT, FLOAT) and (tc in (tr, FLOAT)):
            if tc == INT and self.ctx.cfg.int_overflow != "native":
                return [ir.Assign(cur, self.int_op(ARITH_SYM[op], ir.dup(cur), rhs, s))]
            if tc == INT:
                self.drift_i64(s)
            return [ir.Assign(cur, self.coerce(rhs, tc), f"{ARITH_SYM[op]}=")]
        combined = ast.copy_location(ast.BinOp(left=tgt, op=s.op, right=s.value), s)
        return self.assign_to(tgt, self.expr(combined))

    def drift_i64(self, s: ast.AST) -> None:
        self.ctx.col.drift("PY2RS041", s, "i64 arithmetic")

    # -- control flow ---------------------------------------------------------------------
    def _hoist(
        self, test: ast.expr, allowed: bool, s: ast.stmt
    ) -> tuple[list[tuple[str, ast.expr]], ast.expr]:
        hoisted = hoist_walrus(test)
        if hoisted is None or (hoisted[0] and not allowed):
            raise Unsupported("PY2RS021", "walrus (:=) in a position that cannot be hoisted", s)
        return hoisted

    def _lets(self, binds: list[tuple[str, ast.expr]]) -> list[ir.RStmt]:
        return [st for name, value in binds for st in self.bind(name, self.expr(value))]

    def _narrowable(
        self, test: ast.expr, op: type, *, scoped: bool = False
    ) -> tuple[str, Var] | None:
        """Find a simple None comparison on a local Option."""
        if not (
            isinstance(test, ast.Compare)
            and len(test.ops) == 1
            and isinstance(test.ops[0], op)
            and isinstance(test.left, ast.Name)
            and isinstance(test.comparators[0], ast.Constant)
            and test.comparators[0].value is None
        ):
            return None
        var = self.lookup(test.left.id)
        if (
            var is None
            or var.ty.name != "Option"
            or (not scoped and test.left.id in self.reassigned)
        ):
            return None
        return test.left.id, var

    def _narrow_guard(self, s: ast.If) -> list[ir.RStmt] | None:
        """`if x is None: return` -> `let x = match x.clone() { Some(v) => v, None => { return } };`"""
        found = self._narrowable(s.test, ast.Is)
        exits = (ast.Return, ast.Raise, ast.Continue, ast.Break)
        if found is None or s.orelse or not isinstance(s.body[-1], exits):
            return None
        name, var = found
        inner = arg(var.ty)
        body = self.scoped(s.body, s.lineno)
        value = ir.Var(name="v", ty=inner)
        arms = [
            ir.Arm(
                ir.PExpr(ir.Call(func=ir.Path(path="Some"), args=[value])),
                [ir.Return(value, tail=True)],
            ),
            ir.Arm(ir.PExpr(ir.Lit(kind="none")), body),
        ]
        subj_expr = self.var(var)
        subject: ir.RExpr = (
            subj_expr
            if is_copy(var.ty) and not is_ref(var.ty)
            else ir.CloneX(operand=subj_expr, ty=var.ty)
        )
        narrowed = self.declare(name, inner)
        init = ir.BlockX(stmts=[ir.MatchS(subject, arms)], ty=inner)
        return [ir.Let(ir.PVar(narrowed.rust, name in self.mutated), None, init)]

    def st_If(self, s: ast.If) -> list[ir.RStmt]:
        guard = self._narrow_guard(s)
        if guard is not None:
            return guard
        binds, test = self._hoist(s.test, True, s)
        return [*self._lets(binds), self._if_chain(s, test)]

    def _narrowed_for_stmts(
        self, stmts: list[ast.stmt], test: ast.expr, *, positive: bool
    ) -> tuple[dict[str, Var], dict[tuple[str, str], tuple[Var, RType]]]:
        vars_nn, attrs_nn = self._test_narrowings(test, positive=positive)
        safe_v = {n: v for n, v in vars_nn.items() if _keeps_non_null(stmts, n)}
        safe_a = {
            (o, a): val for (o, a), val in attrs_nn.items() if _keeps_non_null_attr(stmts, o, a)
        }
        return safe_v, safe_a

    def _if_body(self, s: ast.If, test: ast.expr) -> list[ir.RStmt]:
        safe_v, safe_a = self._narrowed_for_stmts(s.body, test, positive=True)
        if not safe_v and not safe_a:
            return self.scoped(s.body, s.lineno)
        before_v, before_a = self.non_null, self.non_null_attrs
        self.non_null = {**before_v, **safe_v}
        self.non_null_attrs = {**before_a, **safe_a}
        try:
            return self.scoped(s.body, s.lineno)
        finally:
            self.non_null = before_v
            self.non_null_attrs = before_a

    def _regex_guard(
        self, s: ast.If, test: ast.expr
    ) -> tuple[ir.RExpr, ir.Pat, list[ir.RStmt]] | None:
        if not isinstance(test, ast.Name):
            return None
        name = test.id
        var = self.lookup(name)
        match_ty = T("rt::re::Match")
        if var is None or var.ty != T("Option", match_ty):
            return None
        if not _keeps_non_null(s.body, name, allow_terminal_reset=False):
            return None
        if not any(
            isinstance(node, ast.Name) and node.id == name
            for stmt in s.body
            for node in ast.walk(stmt)
        ):
            return None
        self.push()
        try:
            bound = self.var(self.declare(name, match_ty))
            body = self.block(s.body, after=s.lineno)
        finally:
            self.pop()
        subject = ir.CloneX(operand=self.var(var), ty=var.ty)
        binding = ir.PExpr(ir.Call(func=ir.Path(path="Some"), args=[bound]))
        return subject, binding, body

    def _option_if_let_guard(
        self, s: ast.If, test: ast.expr
    ) -> tuple[ir.RExpr, ir.Pat, list[ir.RStmt]] | None:
        found = self._narrowable(test, ast.IsNot, scoped=True)
        truthy_only = False
        if found is None and isinstance(test, ast.Name):
            var = self.lookup(test.id)
            if var is not None and var.ty.name == "Option":
                found = (test.id, var)
                truthy_only = True
        if found is None:
            return None
        name, var = found
        inner = arg(var.ty)
        model = self.ctx.model_by_rust(peel(inner).name)
        is_always_truthy_model = (
            model is not None and "__bool__" not in model.methods and "__len__" not in model.methods
        )
        if truthy_only:
            if not is_always_truthy_model:
                return None
        elif inner not in (STR, INT, FLOAT, BOOL, VALUE) and not is_always_truthy_model:
            return None
        if not _keeps_non_null(s.body, name, allow_terminal_reset=False):
            return None
        if not any(
            isinstance(node, ast.Name) and node.id == name
            for stmt in s.body
            for node in ast.walk(stmt)
        ):
            return None
        subject_val = self.var(var)
        subject: ir.RExpr = (
            subject_val
            if is_copy(inner) and not is_ref(var.ty)
            else ir.CloneX(operand=subject_val, ty=var.ty)
        )
        self.push()
        try:
            bound = self.var(self.declare(name, inner))
            body = self.block(s.body, after=s.lineno)
        finally:
            self.pop()
        binding = ir.PExpr(ir.Call(func=ir.Path(path="Some"), args=[bound]))
        return subject, binding, body

    def _if_chain(self, s: ast.If, test: ast.expr) -> ir.IfS:
        guard = self._regex_guard(s, test) or self._option_if_let_guard(s, test)
        if guard is None:
            cond, binding, then = self.cond(test), None, self._if_body(s, test)
        else:
            cond, binding, then = guard
        other: list[ir.RStmt] | None = None
        if s.orelse:
            safe_v, safe_a = self._narrowed_for_stmts(s.orelse, test, positive=False)
            before_v, before_a = self.non_null, self.non_null_attrs
            if safe_v:
                self.non_null = {**before_v, **safe_v}
            if safe_a:
                self.non_null_attrs = {**before_a, **safe_a}
            try:
                if len(s.orelse) == 1 and isinstance(s.orelse[0], ast.If):
                    nested = s.orelse[0]
                    other = [self._if_chain(nested, self._hoist(nested.test, False, nested)[1])]
                    other[0].span = self.sp(nested)
                else:
                    other = self.scoped(s.orelse, s.body[-1].end_lineno or s.lineno)
            finally:
                self.non_null = before_v
                self.non_null_attrs = before_a
        return ir.IfS(cond, then, other, binding)

    def st_While(self, s: ast.While) -> list[ir.RStmt]:
        if s.orelse:
            raise Unsupported("PY2RS003", "while/else", s)
        binds, test = self._hoist(s.test, True, s)
        if not binds:
            return [ir.WhileS(self.cond(test), self.scoped(s.body, s.lineno))]
        self.push()
        try:
            lets = self._lets(binds)
            guard = ir.IfS(ir.Un(op="!", operand=self.cond(test), ty=BOOL), [ir.Break()])
            body = self.block(s.body, after=s.lineno)
        finally:
            self.pop()
        return [ir.LoopS([*lets, guard, *body])]

    def st_For(self, s: ast.For) -> list[ir.RStmt]:
        if s.orelse:
            raise Unsupported("PY2RS003", "for/else", s)
        if any(isinstance(n, ast.Name) and n.id in self.leaky for n in ast.walk(s.target)):
            raise Unsupported("PY2RS039", "loop variable used after the loop", s)
        inplace = self._inplace_iter(s)
        source = None if inplace else self.expr(s.iter)
        if (
            source is not None
            and self.shared
            and isinstance(source, ir.Borrow)
            and peel(source.ty).name == "Vec"
            and not isinstance(s.target, ast.Starred)
        ):
            return self._index_loop(s, source)
        it = inplace or self.as_iter(source if source is not None else self.expr(s.iter), s.iter)
        if (
            isinstance(it, ir.Method)
            and it.name == "into_iter"
            and isinstance(it.recv, ir.Method)
            and it.recv.name == "collect"
            and any(isinstance(part, ir.Borrow) for part in ir.walk(it.recv))
        ):
            if any(
                isinstance(node, ast.Call | ast.Delete)
                or (isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store))
                for statement in s.body
                for node in ast.walk(statement)
            ):
                self.drift("PY2RS063", s, "loop body may mutate the iterated container")
            it = self._owned_iterator(it)
        self.push()
        try:
            pat, rebinds = self._loop_target(s.target, arg(it.ty))
            body = self.block(s.body, after=s.lineno)
        finally:
            self.pop()
        return [ir.ForS(pat, it, [*rebinds, *body])]

    def _index_loop(self, s: ast.For, source: ir.Borrow) -> list[ir.RStmt]:
        """`for x in xs` over a list is index-based, like Python's list iterator: elements added
        during the loop are visited, and no borrow is held while the body runs."""
        out: list[ir.RStmt] = []
        handle = source.operand
        if not isinstance(handle, ir.Var):  # evaluate `for x in f():` once
            seq = self._tmp_name()
            out.append(ir.Let(ir.PVar(seq), None, handle))
            handle = ir.Var(name=seq, ty=handle.ty)
        idx = self._tmp_name()
        out.append(ir.Let(ir.PVar(idx, True), None, ir.lit("int", 0, T("usize"), None)))
        elem = arg(source.ty)
        size = ir.method(ir.Borrow(operand=ir.dup(handle), ty=source.ty), "len", ty=T("usize"))
        cond = ir.Bin(op="<", left=ir.Var(name=idx, ty=T("usize")), right=size, ty=BOOL)
        item = ir.Index(
            base=ir.Borrow(operand=ir.dup(handle), ty=source.ty),
            index=ir.Var(name=idx, ty=T("usize")),
            ty=elem,
        )
        self.push()
        try:
            pat, rebinds = self._loop_target(s.target, elem)
            step = ir.Assign(
                ir.Var(name=idx, ty=T("usize")), ir.lit("int", 1, T("usize"), None), "+="
            )
            body = [ir.Let(pat, None, item), step, *rebinds, *self.block(s.body, after=s.lineno)]
        finally:
            self.pop()
        return [*out, ir.WhileS(cond, body)]

    def _inplace_iter(self, s: ast.For) -> ir.RExpr | None:
        """`for a in accs: a.total += 5` changes the elements of `accs`, so the loop borrows them
        mutably (a clone would be changed instead). Only a local list or dict values qualify."""
        names = {n.id for n in ast.walk(s.target) if isinstance(n, ast.Name)}
        if not names & self.loop_inplace:
            return None
        src, method = s.iter, "iter_mut"
        if (
            isinstance(src, ast.Call)
            and isinstance(src.func, ast.Attribute)
            and src.func.attr == "values"
            and not src.args
        ):
            src, method = src.func.value, "values_mut"
        if isinstance(src, ast.Name) and isinstance(s.target, ast.Name):
            base = self.expr(src)
            ty = peel(base.ty)
            elem = arg(ty, 1) if ty.name == MAP else arg(ty)
            mutable = elem.name in MUTABLE_TYPES or self.ctx.model_by_rust(elem.name) is not None
            if mutable and ty.name == ("Vec" if method == "iter_mut" else MAP):
                return ir.method(base, method, ty=T("Iter", T("&mut", elem)))
            if not mutable:
                return None  # an int or str element is rebound, not changed in place
        raise Unsupported(
            "PY2RS040",
            "the loop variable is changed in place; iterate a local list (or its values()) directly",
            s,
        )

    def _loop_target(self, target: ast.expr, ty: RType) -> tuple[ir.Pat, list[ir.RStmt]]:
        """Names bound before the loop are ASSIGNED by it (Python keeps the last value after the
        loop), so the Rust pattern uses a fresh name and the body starts with the assignment."""
        if isinstance(target, ast.Name) and target.id != "_":
            existing = self.lookup(target.id)
            if existing is None:
                return self.bind_target(target, ty, allow_mut=True), []
            if not compatible(existing.ty, ty):
                raise Unsupported("PY2RS039", f"loop changes the type of {target.id}", target)
            tmp = f"{existing.rust.removeprefix('r#')}_item"
            value = ir.Var(name=tmp, ty=ty)
            return ir.PVar(tmp), [ir.Assign(self.var(existing), self.coerce(value, existing.ty))]
        if isinstance(target, ast.Tuple) and not any(
            isinstance(e, ast.Starred) for e in target.elts
        ):
            kids = [
                ty.args[i] if ty.name == "tuple" and i < len(ty.args) else UNKNOWN
                for i in range(len(target.elts))
            ]
            parts = [self._loop_target(e, k) for e, k in zip(target.elts, kids, strict=False)]
            return ir.PTuple([p for p, _ in parts]), [st for _, sts in parts for st in sts]
        return self.bind_target(target, ty, allow_mut=True), []

    # -- match ----------------------------------------------------------------------------
    def _is_enum(self, ty: RType) -> bool:
        return ty.name in self.ctx.lit_enums or any(
            e.rust == ty.name for e in self.ctx.enums.values()
        )

    def st_Match(self, s: ast.Match) -> list[ir.RStmt]:
        subject = self.expr(s.subject)
        ty = peel(subject.ty)
        if ty == STR:
            subject = self.as_str(subject)
        elif ty not in (INT, BOOL) and not self._is_enum(ty):
            raise Unsupported("PY2RS020", f"match on a value of type {ty.rust()}", s)
        arms: list[ir.Arm] = []
        catch_all = False
        for case in s.cases:
            self.push()
            try:
                pat = self._pattern(case.pattern, ty)
                guard = self.cond(case.guard) if case.guard else None
                body = self.block(case.body, after=case.pattern.lineno)
            finally:
                self.pop()
            catch_all |= (
                isinstance(case.pattern, ast.MatchAs)
                and case.pattern.pattern is None
                and guard is None
            )
            arms.append(ir.Arm(pat, body, guard, span=self.sp(case.pattern)))
        if not catch_all and not self._exhaustive(ty, arms):
            arms.append(ir.Arm(ir.PWild(), []))
        return [ir.MatchS(subject, arms)]

    def _exhaustive(self, ty: RType, arms: list[ir.Arm]) -> bool:
        """Do the (unguarded) literal/path patterns cover every value of a bool or enum subject?"""
        seen: set[str] = set()
        stack: list[ir.Pat] = [a.pat for a in arms if a.guard is None]
        while stack:
            p = stack.pop()
            if isinstance(p, ir.POr):
                stack += p.alts
            elif isinstance(p, ir.PExpr):
                seen.add(expr_text(p.expr))
        if ty == BOOL:
            return {"true", "false"} <= seen
        table = self.ctx.lit_enums.get(ty.name)
        variants = (
            set(table.values())
            if table
            else next(
                (set(e.members.values()) for e in self.ctx.enums.values() if e.rust == ty.name),
                set(),
            )
        )
        return bool(variants) and {f"{ty.name}::{v}" for v in variants} <= seen

    def _pattern(self, p: ast.pattern, ty: RType) -> ir.Pat:
        if isinstance(p, ast.MatchValue):
            lit = self.expr(p.value)
            if self._is_enum(ty):
                lit = self.coerce(lit, ty)
            if peel(lit.ty) not in (STR, INT, BOOL) and peel(lit.ty) != ty:
                raise Unsupported("PY2RS020", f"value pattern of type {peel(lit.ty).rust()}", p)
            return ir.PExpr(lit)
        if isinstance(p, ast.MatchSingleton) and isinstance(p.value, bool):
            return ir.PExpr(ir.lit("bool", p.value, BOOL))
        if isinstance(p, ast.MatchOr):
            return ir.POr([self._pattern(x, ty) for x in p.patterns])
        if isinstance(p, ast.MatchAs):
            inner = self._pattern(p.pattern, ty) if p.pattern else None
            if p.name is None:
                return inner or ir.PWild()
            bound = self.declare(p.name, ty).rust
            return ir.PBind(bound, inner) if inner else ir.PVar(bound)
        raise Unsupported("PY2RS020", f"{type(p).__name__} pattern", p)
