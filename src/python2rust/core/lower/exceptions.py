"""raise / try / except / else / finally / `with suppress` -> Result values and labeled blocks.

A `try` body is a labeled block `'tryN: { ... Ok(()) }` yielding `Result<(), rt::PyError>`; a raise,
or a fallible call inside it, is `break 'tryN Err(..)`, so `return`/`break`/`continue` in the body
keep working natively. After the block a `match` runs the handlers (`Err(e) if e.is_a(&K)`), the
`else` clause (the `Ok` arm) and propagates anything else (`return Err(e)`, or a break to the next
enclosing try). `finally` runs after the handler `match` and before the error propagates; it is
unsupported (a TODO) when the try, its handlers or its else contain `return`/`break`/`continue`,
and, like all drop-style cleanup, it does not run on a panic. Exception kinds form the static tree
in `python2rust-rt` (`ExcKind`); `except A, B` is `is_a` guards, so base classes catch subclasses.
"""

from __future__ import annotations

import ast

from ..ir import nodes as ir
from ..ir.rtypes import BOOL, UNIT, RType, T, peel
from ..ir.types import dotted
from ..passes.raises import class_name, handler_kinds, is_a, kind_ref, parents
from .lowerer import Unsupported, Var, local_name
from .modelcalls import ModelCalls

PYERR = T("rt::PyError")
RESULT_UNIT = T("Result", UNIT, PYERR)


def _ok(value: ir.RExpr) -> ir.RExpr:
    return ir.Call(func=ir.Path(path="Ok"), args=[value], ty=T("Result", value.ty, PYERR))


def _err(value: ir.RExpr) -> ir.RExpr:
    return ir.Call(func=ir.Path(path="Err"), args=[value])


def _has_exit(stmts: list[ast.stmt], in_loop: bool = False) -> bool:
    """Does `stmts` contain a return, or a break/continue that leaves them?"""
    for st in stmts:
        for node in ast.walk(st):
            if isinstance(node, ast.Return):
                return True
        if isinstance(st, ast.Break | ast.Continue) and not in_loop:
            return True
        loop = isinstance(st, ast.For | ast.While | ast.AsyncFor)
        for fld in ("body", "orelse", "finalbody"):
            inner = getattr(st, fld, None)
            if isinstance(inner, list) and _has_exit(inner, in_loop or (loop and fld == "body")):
                return True
        for h in getattr(st, "handlers", []):
            if _has_exit(h.body, in_loop):
                return True
    return False


class ExceptionLowerer(ModelCalls):
    def scoped(self, stmts: list[ast.stmt], after: int) -> list[ir.RStmt]:
        raise NotImplementedError

    def block(self, stmts: list[ast.stmt], tail: bool = False, after: int = 0) -> list[ir.RStmt]:
        raise NotImplementedError

    def bind(self, name: str, e: ir.RExpr, declared: RType | None = None) -> list[ir.RStmt]:
        raise NotImplementedError

    # -- helpers ----------------------------------------------------------------------------
    def kind_expr(self, name: str | None, node: ast.AST) -> ir.RExpr:
        path = kind_ref(self.ctx, name) if name else None
        if path is None:
            raise Unsupported(
                "PY2RS024", f"unknown exception class {name}: add it to exception_map", node
            )
        return ir.Ref(operand=ir.Path(path=path), ty=T("&", T("rt::ExcKind")))

    def propagate(self, err: ir.RExpr, node: ast.AST) -> ir.RStmt:
        if self.try_labels:
            return ir.Break(label=self.try_labels[-1], value=_err(err))
        if not self.fallible:
            raise Unsupported(
                "PY2RS024", "an exception escapes a function that is not fallible", node
            )
        return ir.Return(_err(err))

    def unhandled(self, err: ir.RExpr, node: ast.AST) -> ir.RStmt:
        """Propagate `err`; in a function that cannot fail it is unreachable, so it is a panic."""
        if self.try_labels or self.fallible:
            return self.propagate(err, node)
        macro = ir.Macro(name="panic", args=[err], template="unhandled exception: {}")
        return ir.ExprS(macro)

    def _message(self, exc: ast.expr) -> ir.RExpr:
        if not isinstance(exc, ast.Call) or not exc.args:
            return ir.lit("str", "", ir.UNKNOWN)
        if len(exc.args) > 1 or exc.keywords:
            raise Unsupported("PY2RS024", "exception with several arguments or keywords", exc)
        arg0 = self.expr(exc.args[0])
        shown = self._shown(arg0, exc)
        return shown

    def _is_str(self, node: ast.expr) -> bool:
        from ..ir.rtypes import STR, peel

        return peel(self.expr(node).ty) == STR

    def _shown(self, e: ir.RExpr, node: ast.AST) -> ir.RExpr:
        from ..ir.rtypes import INT, peel
        from .fstrings import display

        shown = display(self, e, node)
        return ir.method(shown, "to_string", ty=ir.UNKNOWN) if peel(e.ty) == INT else shown

    # -- raise -------------------------------------------------------------------------------
    def st_Raise(self, s: ast.Raise) -> list[ir.RStmt]:
        if s.exc is None:
            if not self.handlers:
                raise Unsupported("PY2RS024", "bare raise outside an except block", s)
            return [self.propagate(ir.Var(name=self.handlers[-1][0], ty=PYERR), s)]
        if isinstance(s.exc, ast.Name) and (var := self.lookup(s.exc.id)) and var.ty == PYERR:
            return [self.propagate(self.var(var), s)]  # `raise e` re-raises the caught error
        name = class_name(s.exc)
        if name == "HTTPException" and isinstance(s.exc, ast.Call):
            from . import fastapi as fastapi_lower

            parsed = fastapi_lower.http_exception_call(s.exc)
            if parsed is not None:
                code_val, detail_node = parsed
                err = ir.Call(
                    func=ir.Path(path="rt::PyError::http"),
                    args=[
                        fastapi_lower.status_expr(code_val, self.expr),
                        fastapi_lower.detail_expr(detail_node, self.expr, self._shown),
                    ],
                    ty=PYERR,
                )
                return [self.propagate(err, s)]
        kind = self.kind_expr(name, s)
        if not isinstance(s.exc, ast.Call) or not s.exc.args:
            err: ir.RExpr = ir.Call(func=ir.Path(path="rt::PyError::bare"), args=[kind], ty=PYERR)
        else:
            if (
                name
                and is_a(name, "KeyError", parents(self.ctx))
                and not self._is_str(s.exc.args[0])
            ):
                raise Unsupported("PY2RS024", "KeyError with an argument that is not a str", s)
            err = ir.Call(
                func=ir.Path(path="rt::PyError::new"), args=[kind, self._message(s.exc)], ty=PYERR
            )
        if s.cause is not None and not (
            isinstance(s.cause, ast.Constant) and s.cause.value is None
        ):
            cause = self.expr(s.cause)
            if cause.ty != PYERR:
                raise Unsupported("PY2RS024", "`raise ... from` needs a caught exception", s)
            err = ir.method(err, "with_cause", cause, ty=PYERR)
        return [self.propagate(err, s)]

    # -- try ---------------------------------------------------------------------------------
    def _next_label(self) -> int:
        self._labels += 1
        return self._labels

    def _handler_guard(self, var: str, kinds: list[str] | None, node: ast.AST) -> ir.RExpr | None:
        if kinds is None:
            return None
        tests = [
            ir.method(ir.Var(name=var, ty=PYERR), "is_a", self.kind_expr(k, node), ty=BOOL)
            for k in kinds
        ]
        out = tests[0]
        for t in tests[1:]:
            out = ir.Bin(op="||", left=out, right=t, ty=BOOL)
        return out

    def st_Try(self, s: ast.Try) -> list[ir.RStmt]:
        n = self._next_label()
        label, rname = f"try{n}", f"res{n}"
        table = parents(self.ctx)
        pairs = [(h, handler_kinds(h)) for h in s.handlers]
        guarded: set[str] = set()
        for h, kinds in pairs:
            for k in kinds if kinds is not None else ["BaseException"]:
                if k not in table and k not in self.ctx.cfg.exception_map:
                    raise Unsupported("PY2RS012", f"unknown exception class {k} in except", h)
                guarded.add(k)
        if s.finalbody and _has_exit(
            [*s.body, *s.orelse, *(b for h in s.handlers for b in h.body)]
        ):
            raise Unsupported(
                "PY2RS012", "try/finally containing return, break or continue", s,
                hint="the finally block would be skipped on that exit; restructure or port by hand",
            )  # fmt: skip
        out_names = self._bound_by(s)
        self.hoist -= set(out_names)  # they leave the block as the Ok value instead
        self.try_labels.append(label)
        self.catch_stack.append(guarded)
        self.push()
        try:
            body = self.block(s.body, after=s.lineno)
            values = [self.lookup(n) for n in out_names]
        finally:
            self.pop()
            self.try_labels.pop()
            self.catch_stack.pop()
        found = [(n, v) for n, v in zip(out_names, values, strict=True) if v is not None]
        if found:
            return self._try_value(s, n, label, rname, body, pairs, found)
        block = ir.BlockX(stmts=body, tail=_ok(ir.Lit(kind="unit")), label=label, ty=RESULT_UNIT)
        stmts: list[ir.RStmt] = [ir.Let(ir.PVar(rname), RESULT_UNIT, block)]
        hlabel = f"hdl{n}"
        if s.finalbody:
            self.try_labels.append(hlabel)  # errors in handlers/else must still run `finally`
        try:
            arms = self._arms(s, n, pairs)
        finally:
            if s.finalbody:
                self.try_labels.pop()
        match = ir.MatchS(ir.Var(name=rname, ty=RESULT_UNIT), arms)
        if not s.finalbody:
            return [*stmts, match]
        hblock = ir.BlockX(
            stmts=[match], tail=_ok(ir.Lit(kind="unit")), label=hlabel, ty=RESULT_UNIT
        )
        out = f"out{n}"
        fin = self.scoped(s.finalbody, s.body[-1].end_lineno or s.lineno)
        rethrow = ir.MatchS(
            ir.Var(name=out, ty=RESULT_UNIT),
            [
                ir.Arm(
                    ir.PExpr(_err(ir.Var(name="e"))),
                    [self.unhandled(ir.Var(name="e", ty=PYERR), s)],
                ),
                ir.Arm(ir.PWild(), []),
            ],
        )
        return [*stmts, ir.Let(ir.PVar(out), RESULT_UNIT, hblock), *fin, rethrow]

    def _arms(
        self, s: ast.Try, n: int, pairs: list[tuple[ast.ExceptHandler, list[str] | None]]
    ) -> list[ir.Arm]:
        ok_body = self.scoped(s.orelse, s.body[-1].end_lineno or s.lineno) if s.orelse else []
        arms = [ir.Arm(ir.PExpr(_ok(ir.Lit(kind="unit"))), ok_body)]
        for i, (h, kinds) in enumerate(pairs):
            var = local_name(h.name) if h.name else f"err{n}_{i}"
            self.push()
            try:
                if h.name:
                    self.declare(h.name, PYERR)
                self.handlers.append((var, set(kinds or ["BaseException"])))
                body = self.block(h.body, after=h.lineno)
            finally:
                self.handlers.pop()
                self.pop()
            guard = self._handler_guard(var, kinds, h)
            arms.append(ir.Arm(ir.PExpr(_err(ir.Var(name=var))), body, guard))
        last = f"e{n}"
        tail = self.unhandled(ir.Var(name=last, ty=PYERR), s)
        arms.append(ir.Arm(ir.PExpr(_err(ir.Var(name=last))), [tail]))
        return arms

    def _bound_by(self, s: ast.Try) -> list[str]:
        """Names the try body introduces and later code reads, when every handler leaves the flow."""
        exits = (ast.Return, ast.Raise, ast.Continue, ast.Break)
        if s.finalbody or not all(isinstance(h.body[-1], exits) for h in s.handlers):
            return []
        names: list[str] = []
        for st in s.body:
            targets = st.targets if isinstance(st, ast.Assign) else []
            if isinstance(st, ast.AnnAssign) and st.value is not None:
                targets = [st.target]
            for t in targets:
                if isinstance(t, ast.Name) and t.id in self.hoist and self.lookup(t.id) is None:
                    names.append(t.id)
        return list(dict.fromkeys(names))

    def _try_value(
        self,
        s: ast.Try,
        n: int,
        label: str,
        rname: str,
        body: list[ir.RStmt],
        pairs: list[tuple[ast.ExceptHandler, list[str] | None]],
        found: list[tuple[str, Var]],
    ) -> list[ir.RStmt]:
        """`let (x,) = match 'try: {...; Ok((x,))} { Ok(v) => v, Err(..) => return .. };`"""

        def values() -> ir.RExpr:
            items: list[ir.RExpr] = [ir.Var(name=v.rust, ty=v.ty) for _, v in found]
            return ir.TupleX(elems=items, ty=T("tuple", *(v.ty for _, v in found)))

        ty = T("Result", T("tuple", *(v.ty for _, v in found)), PYERR)
        block = ir.BlockX(stmts=body, tail=_ok(values()), label=label, ty=ty)
        self.push()
        try:
            for name, v in found:
                self.frames[-1][name] = v
            arms = self._arms(s, n, pairs)
        finally:
            self.pop()
        arms[0] = ir.Arm(ir.PExpr(_ok(values())), [*arms[0].body, ir.Return(values(), tail=True)])
        match = ir.MatchS(ir.Var(name=rname, ty=ty), arms)
        pats: list[ir.Pat] = []
        for name, v in found:
            self.frames[-1][name] = v
            pats.append(ir.PVar(v.rust, name in self.mutated))
        return [
            ir.Let(ir.PVar(rname), None, block),
            ir.Let(ir.PTuple(pats), None, ir.BlockX(stmts=[match])),
        ]

    # -- with / async with -------------------------------------------------------------------
    def st_With(self, s: ast.With) -> list[ir.RStmt]:
        item = s.items[0].context_expr if len(s.items) == 1 else None
        if (
            isinstance(item, ast.Call)
            and dotted(item.func).split(".")[-1] == "suppress"
            and item.args
            and s.items[0].optional_vars is None
        ):
            handler = ast.ExceptHandler(
                type=item.args[0]
                if len(item.args) == 1
                else ast.Tuple(elts=list(item.args), ctx=ast.Load()),
                name=None,
                body=[ast.Pass()],
            )
            node = ast.Try(body=s.body, handlers=[handler], orelse=[], finalbody=[])
            ast.copy_location(node, s)
            ast.copy_location(handler, s)
            ast.fix_missing_locations(node)
            return self.st_Try(node)
        return self._lower_with(s, s.items, s.body, is_async=False)

    def st_AsyncWith(self, s: ast.AsyncWith) -> list[ir.RStmt]:
        return self._lower_with(s, s.items, s.body, is_async=True)

    def _body_fetches_cursor(self, body: list[ast.stmt], cur_name: str) -> bool:
        for st in body:
            for n in ast.walk(st):
                if (
                    isinstance(n, ast.Attribute)
                    and isinstance(n.value, ast.Name)
                    and n.value.id == cur_name
                    and n.attr in ("fetchone", "fetchall", "fetchmany", "rowcount")
                ):
                    return True
        return False

    def _exec_kind_of(self, ty: RType) -> str | None:
        base = peel(ty)
        if base.name == "sqlx::PgPool":
            return "pgpool"
        if base.name == "sqlx::PgConnection":
            return "pgconn_deref" if ty.name == "&mut" else "pgconn"
        if base.name in (
            "sqlx::pool::PoolConnection<sqlx::Postgres>",
            "sqlx::Transaction<'_, sqlx::Postgres>",
        ):
            return "pgconn_deref"
        if base.name == "postgres::Client":
            return "pgsync"
        if base.name == "duckdb::Connection":
            return "duckdb"
        if base.name == "rusqlite::Connection":
            return "sqlite"
        return None

    def _lower_with(
        self,
        s: ast.With | ast.AsyncWith,
        items: list[ast.withitem],
        body: list[ast.stmt],
        *,
        is_async: bool,
    ) -> list[ir.RStmt]:
        if not items:
            return self.block(body, after=s.lineno)
        head_item, *rest_items = items
        ctx_expr = head_item.context_expr
        target = head_item.optional_vars
        if target is not None and not isinstance(target, ast.Name):
            raise Unsupported("PY2RS025", "with target must be a simple variable name", s)
        var_name = target.id if isinstance(target, ast.Name) else None

        # 1. `conn.cursor(...)` -> scoped cursor handle backed by the DB connection
        if (
            isinstance(ctx_expr, ast.Call)
            and isinstance(ctx_expr.func, ast.Attribute)
            and ctx_expr.func.attr == "cursor"
        ):
            conn_e = self.expr(ctx_expr.func.value)
            exec_kind = self._exec_kind_of(conn_e.ty)
            if exec_kind is not None:
                return self._with_cursor(
                    s, conn_e, exec_kind, var_name, rest_items, body, is_async=is_async
                )

        # 2. `pool.connection()` / `pool.acquire()` -> sqlx PoolConnection (auto-returned on Drop)
        if (
            is_async
            and isinstance(ctx_expr, ast.Call)
            and isinstance(ctx_expr.func, ast.Attribute)
            and ctx_expr.func.attr in ("connection", "acquire")
        ):
            pool_e = self.expr(ctx_expr.func.value)
            if peel(pool_e.ty).name == "sqlx::PgPool":
                return self._with_pg_acquire(s, pool_e, var_name, rest_items, body)

        # 3. `conn.transaction()` -> sqlx Transaction (commit at block end, rollback on Drop)
        if (
            is_async
            and isinstance(ctx_expr, ast.Call)
            and isinstance(ctx_expr.func, ast.Attribute)
            and ctx_expr.func.attr == "transaction"
        ):
            conn_e = self.expr(ctx_expr.func.value)
            exec_kind = self._exec_kind_of(conn_e.ty)
            if exec_kind in ("pgpool", "pgconn", "pgconn_deref"):
                conn_name = (
                    ctx_expr.func.value.id if isinstance(ctx_expr.func.value, ast.Name) else None
                )
                return self._with_pg_tx(s, conn_e, exec_kind, var_name, conn_name, rest_items, body)

        # 4. General RAII `with expr [as var]:` / `async with expr [as var]:`
        try:
            entered = self.expr(ctx_expr)
        except Unsupported as exc:
            raise Unsupported("PY2RS025", exc.construct, s) from exc
        entered_base = peel(entered.ty)
        if is_async and entered_base.name == "std::sync::Arc<tokio::sync::Mutex<()>>":
            self.ctx.templates += 1
            guard_e = ir.Template(template="{0}.lock_owned().await", args=[entered], ty=UNIT)
            guard_name = local_name(var_name) if var_name else "_guard"
            self.push()
            try:
                stmts: list[ir.RStmt] = [ir.Let(ir.PVar(guard_name), None, guard_e)]
                stmts.extend(
                    self._lower_with(s, rest_items, body, is_async=True)
                    if rest_items
                    else self.block(body, after=s.lineno)
                )
            finally:
                self.pop()
            return [ir.ExprS(ir.BlockX(stmts=stmts))]
        if is_async and entered_base.name == "std::sync::Arc<tokio::sync::Semaphore>":
            self.ctx.templates += 1
            tpl = "{0}.acquire_owned().await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))"
            if self.catches("RuntimeError"):
                permit_e: ir.RExpr = self.question(
                    ir.Template(template=tpl, args=[entered], ty=UNIT), UNIT, s
                )
            else:
                self.drift("PY2RS045", s, "Semaphore.acquire() panics on error outside a try")
                permit_e = ir.Template(template=f"rt::or_panic({tpl})", args=[entered], ty=UNIT)
            permit_name = local_name(var_name) if var_name else "_permit"
            self.push()
            try:
                stmts = [ir.Let(ir.PVar(permit_name), None, permit_e)]
                stmts.extend(
                    self._lower_with(s, rest_items, body, is_async=True)
                    if rest_items
                    else self.block(body, after=s.lineno)
                )
            finally:
                self.pop()
            return [ir.ExprS(ir.BlockX(stmts=stmts))]
        if is_async and entered_base.name == "Future":
            inner_ty = entered.ty.args[0] if entered.ty.args else UNIT
            fallible = len(entered.ty.args) > 1
            awaited: ir.RExpr = ir.AwaitX(operand=entered, ty=inner_ty)
            entered = self.question(awaited, inner_ty, s) if fallible else awaited
        elif not entered.ty.known:
            raise Unsupported(
                "PY2RS025", "async with" if is_async else "with (unknown context manager)", s
            )

        self.push()
        try:
            stmts: list[ir.RStmt] = []
            if var_name is not None:
                stmts.extend(self.bind(var_name, entered))
            else:
                stmts.append(ir.Let(ir.PWild(), None, entered))
            stmts.extend(
                self._lower_with(s, rest_items, body, is_async=is_async)
                if rest_items
                else self.block(body, after=s.lineno)
            )
        finally:
            self.pop()
        return [ir.ExprS(ir.BlockX(stmts=stmts))]

    def _with_cursor(
        self,
        s: ast.With | ast.AsyncWith,
        conn_e: ir.RExpr,
        exec_kind: str,
        var_name: str | None,
        rest_items: list[ast.withitem],
        body: list[ast.stmt],
        *,
        is_async: bool,
    ) -> list[ir.RStmt]:
        stmts: list[ir.RStmt] = []
        rows_var: str | None = None
        if var_name is not None and self._body_fetches_cursor(body, var_name):
            rows_var = f"{local_name(var_name)}_rows"
            stmts.append(
                ir.Let(
                    ir.PVar(rows_var, True),
                    T("Vec", T("serde_json::Value")),
                    ir.Call(func=ir.Path(path="Vec::new"), ty=T("Vec", T("serde_json::Value"))),
                )
            )
        cur_ty = T("py2rs::PgCursor" if is_async else "py2rs::SyncCursor")
        prev_cursors = dict(self.cursors)
        self.push()
        try:
            if var_name is not None:
                self.declare(var_name, cur_ty)
                self.cursors[var_name] = (conn_e, exec_kind, rows_var, is_async)
            stmts.extend(
                self._lower_with(s, rest_items, body, is_async=is_async)
                if rest_items
                else self.block(body, after=s.lineno)
            )
        finally:
            self.pop()
            self.cursors = prev_cursors
        return [ir.ExprS(ir.BlockX(stmts=stmts))]

    def _with_pg_acquire(
        self,
        s: ast.With | ast.AsyncWith,
        pool_e: ir.RExpr,
        var_name: str | None,
        rest_items: list[ast.withitem],
        body: list[ast.stmt],
    ) -> list[ir.RStmt]:
        conn_ty = T("sqlx::pool::PoolConnection<sqlx::Postgres>")
        self.ctx.templates += 1
        tpl = "{0}.acquire().await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))"
        if self.catches("RuntimeError"):
            acq: ir.RExpr = self.question(
                ir.Template(template=tpl, args=[pool_e], ty=conn_ty), conn_ty, s
            )
        else:
            self.drift("PY2RS045", s, "pool.connection() panics on error outside a try")
            acq = ir.Template(template=f"rt::or_panic({tpl})", args=[pool_e], ty=conn_ty)
        self.push()
        try:
            stmts: list[ir.RStmt] = []
            if var_name is not None:
                v = self.declare(var_name, conn_ty)
                stmts.append(ir.Let(ir.PVar(v.rust, True), conn_ty, acq))
            else:
                stmts.append(ir.Let(ir.PWild(), None, acq))
            stmts.extend(
                self._lower_with(s, rest_items, body, is_async=True)
                if rest_items
                else self.block(body, after=s.lineno)
            )
        finally:
            self.pop()
        return [ir.ExprS(ir.BlockX(stmts=stmts))]

    def _with_pg_tx(
        self,
        s: ast.With | ast.AsyncWith,
        conn_e: ir.RExpr,
        exec_kind: str,
        var_name: str | None,
        conn_name: str | None,
        rest_items: list[ast.withitem],
        body: list[ast.stmt],
    ) -> list[ir.RStmt]:
        tx_ty = T("sqlx::Transaction<'_, sqlx::Postgres>")
        tx_rust = local_name(var_name) if var_name else f"tx_{self._next_label()}"
        self.ctx.templates += 1
        if exec_kind == "pgpool":
            begin_tpl = "{0}.begin().await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))"
        elif exec_kind == "pgconn_deref":
            begin_tpl = "sqlx::Connection::begin(&mut *{0}).await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))"
        else:
            begin_tpl = "sqlx::Connection::begin(&mut {0}).await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))"
        if self.catches("RuntimeError"):
            begin_e: ir.RExpr = self.question(
                ir.Template(template=begin_tpl, args=[conn_e], ty=tx_ty), tx_ty, s
            )
        else:
            self.drift("PY2RS045", s, "conn.transaction() panics on error outside a try")
            begin_e = ir.Template(template=f"rt::or_panic({begin_tpl})", args=[conn_e], ty=tx_ty)

        self.push()
        try:
            stmts: list[ir.RStmt] = []
            if var_name is not None:
                v = self.declare(var_name, tx_ty)
                tx_rust = v.rust
            elif conn_name is not None:
                # Inside `async with conn.transaction():`, route `conn` operations through the tx
                self.frames[-1][conn_name] = Var(tx_rust, tx_ty)
            stmts.append(ir.Let(ir.PVar(tx_rust, True), None, begin_e))
            inner_stmts = (
                self._lower_with(s, rest_items, body, is_async=True)
                if rest_items
                else self.block(body, after=s.lineno)
            )
            stmts.extend(inner_stmts)
            if not (body and isinstance(body[-1], (ast.Return, ast.Raise))):
                commit_tpl = "{0}.commit().await.map_err(|e| rt::PyError::new(&rt::kinds::RUNTIME_ERROR, e.to_string()))"
                tx_var = ir.Var(name=tx_rust, ty=tx_ty)
                if self.catches("RuntimeError"):
                    commit_e: ir.RExpr = self.question(
                        ir.Template(template=commit_tpl, args=[tx_var], ty=UNIT), UNIT, s
                    )
                else:
                    commit_e = ir.Template(
                        template=f"rt::or_panic({commit_tpl})", args=[tx_var], ty=UNIT
                    )
                stmts.append(ir.ExprS(commit_e))
        finally:
            self.pop()
        return [ir.ExprS(ir.BlockX(stmts=stmts))]


def result_of(ty: RType) -> RType:
    return T("Result", ty, PYERR)
