"""pytest / unittest / doctest -> Rust `#[test]` functions in `#[cfg(test)] mod tests`.

Stable test ids (the CLI maps a failing Rust test back to the Python test with these):

    Python  `<file>::<test>`                      `<file>::<Class>::<test>`         `<file>::<fn> (doctest)`
    Rust    `tests::<test>`                       `tests::<class>_<test>`           `tests::doctest_<fn>`

A `@pytest.mark.parametrize` row `i` becomes its own test: Python id `<file>::<test>[<i>]`, Rust
`tests::<test>_case_<i>` (the row index is the id; `pytest.param(..., id="x")` keeps `x` as a label
in `TestEntry.label`). Every translated test is a `TestEntry` in `TranslateResult.tests`, with
`status` `translated`, `partial` (contains a `todo!()`) or `dropped`. A dropped test is never
silent: it is an item TODO (PY2RS052) plus a `test.dropped` drift entry (PY2RS053), and a weakened
assertion (for example `pytest.raises(match=...)`) is a drift entry too.

Lowered shapes: `assert` -> `assert!`, `assert a == b` -> `assert_eq!` (`!=` -> `assert_ne!`),
`== pytest.approx(...)` -> `rt::approx_eq`, `with pytest.raises(E)` -> `rt::assert_raises("E", ..)`
(panics carry the Python exception class name), parametrize tables, simple fixtures (a single
`return <expr>`) inlined as `let`, `unittest.TestCase` assertion methods, and doctest examples with
literal expected values. Everything else (tmp_path, monkeypatch, capsys, mocks, async, marks such
as skip/xfail, setUp/tearDown) is dropped.
"""

from __future__ import annotations

import ast
import doctest
import itertools
from dataclasses import dataclass, field
from typing import TypedDict

from . import ir, ownership
from .analysis import analyze
from .context import Ctx
from .funcs import docstring, todo_item
from .lowerer import Unsupported
from .names import fn_name, snake
from .rtypes import FLOAT, INT, UNIT
from .stmts import StmtLowerer
from .types import TypeMapper, dotted

BUILTIN_FIXTURES = frozenset(
    [
        "tmp_path",
        "tmp_path_factory",
        "tmpdir",
        "monkeypatch",
        "capsys",
        "capfd",
        "caplog",
        "request",
        "mocker",
        "pytestconfig",
        "event_loop",
        "anyio_backend",
    ]
)
DROPPING_MARKS = frozenset({"skip", "skipif", "xfail", "asyncio", "anyio", "usefixtures"})
RAISABLE = frozenset(
    [
        "Exception",
        "BaseException",
        "LookupError",
        "ArithmeticError",
        "IndexError",
        "KeyError",
        "ValueError",
        "ZeroDivisionError",
        "OverflowError",
        "TypeError",
    ]
)
UNITTEST_ASSERTS = {
    "assertEqual": "{0} == {1}", "assertEquals": "{0} == {1}", "assertNotEqual": "{0} != {1}",
    "assertTrue": "{0}", "assertFalse": "not {0}", "assertIsNone": "{0} is None",
    "assertIsNotNone": "{0} is not None", "assertIn": "{0} in {1}", "assertNotIn": "{0} not in {1}",
}  # fmt: skip
SETUP_NAMES = frozenset({"setUp", "tearDown", "setUpClass", "tearDownClass", "asyncSetUp"})


class TestEntry(TypedDict):
    py_id: str
    py_file: str
    py_line: int
    rust_name: str
    status: str  # translated | partial | dropped
    reason: str | None
    label: str | None


@dataclass
class TestResult:
    __test__ = False  # not a pytest class

    items: list[ir.Item] = field(default_factory=list)
    entries: list[TestEntry] = field(default_factory=list)


def is_test_module(tree: ast.Module, path: str) -> bool:
    stem = path.rsplit("/", 1)[-1].removesuffix(".py")
    if stem.startswith("test_") or stem.endswith("_test"):
        return True
    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            names = [a.name for a in node.names] + [getattr(node, "module", "") or ""]
            if any(n.split(".")[0] in ("pytest", "unittest") for n in names):
                return True
    return False


def _tail(node: ast.expr) -> str:
    return dotted(node.func if isinstance(node, ast.Call) else node)


def is_fixture(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(_tail(d).split(".")[-1] == "fixture" for d in node.decorator_list)


def is_test_function(node: ast.stmt) -> bool:
    return isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith("test")


def is_test_class(node: ast.stmt) -> bool:
    if not isinstance(node, ast.ClassDef):
        return False
    bases = [dotted(b).split(".")[-1] for b in node.bases]
    return node.name.startswith("Test") or "TestCase" in bases


def _static(text: str) -> ir.RExpr:
    """A `&'static str` argument (not a String)."""
    return ir.Ref(operand=ir.lit("str", text, ir.UNKNOWN), elide=True)


class TestLowerer(StmtLowerer):
    """Statement lowering with test-shaped asserts, pytest.raises and unittest assertion methods."""

    __test__ = False

    def _approx(self, node: ast.expr) -> ast.Call | None:
        if isinstance(node, ast.Call) and _tail(node).endswith("approx"):
            return node
        return None

    def st_Assert(self, s: ast.Assert) -> list[ir.RStmt]:
        test = s.test
        msg = f"assert {ast.unparse(test)} ({self.ctx.col.file}:{s.lineno})"
        if (
            isinstance(test, ast.Compare)
            and len(test.ops) == 1
            and isinstance(test.ops[0], ast.Eq | ast.NotEq)
        ):
            left, right = test.left, test.comparators[0]
            approx = self._approx(right) or self._approx(left)
            if approx is not None:
                actual = left if approx is right else right
                return [
                    ir.ExprS(
                        self._approx_assert(
                            s, actual, approx, isinstance(test.ops[0], ast.NotEq), msg
                        )
                    )
                ]
            a, b = self.expr(left), self.expr(right)
            none = [x for x in (a, b) if isinstance(x, ir.Lit) and x.kind == "none"]
            if not none:
                a, b = self._pair(a, b)
                name = "assert_eq" if isinstance(test.ops[0], ast.Eq) else "assert_ne"
                return [ir.ExprS(ir.Macro(name=name, args=[a, b], template=msg, ty=UNIT))]
        return [ir.ExprS(ir.Macro(name="assert", args=[self.cond(test)], template=msg, ty=UNIT))]

    def _approx_assert(
        self, s: ast.Assert, actual: ast.expr, approx: ast.Call, negate: bool, msg: str
    ) -> ir.RExpr:
        kws = {k.arg: k.value for k in approx.keywords}
        if len(approx.args) != 1 or set(kws) - {"rel", "abs"}:
            raise Unsupported("PY2RS052", "pytest.approx with unsupported arguments", s)
        a, e = self.expr(actual), self.expr(approx.args[0])
        if {a.ty, e.ty} - {FLOAT, INT} or a.ty not in (FLOAT, INT):
            raise Unsupported("PY2RS052", "pytest.approx of a non-scalar value", s)
        rel = (
            self.coerce(self.expr(kws["rel"]), FLOAT)
            if "rel" in kws
            else ir.lit("float", 1e-6, FLOAT)
        )
        tol = (
            self.coerce(self.expr(kws["abs"]), FLOAT)
            if "abs" in kws
            else ir.lit("float", 1e-12, FLOAT)
        )
        ok = ir.rt(
            "approx_eq", self.coerce(a, FLOAT), self.coerce(e, FLOAT), rel, tol, ty=ir.UNKNOWN
        )
        test = ir.Un(op="!", operand=ok, ty=ir.UNKNOWN) if negate else ok
        return ir.Macro(name="assert", args=[test], template=msg, ty=UNIT)

    # -- pytest.raises ---------------------------------------------------------------------
    def stmt(self, s: ast.stmt, tail: bool) -> list[ir.RStmt]:
        if (
            isinstance(s, ast.With)
            and len(s.items) == 1
            and _tail(s.items[0].context_expr).endswith(("raises", "assertRaises"))
        ):
            return self._raises(s, s.items[0].context_expr)
        return super().stmt(s, tail)

    def _raises(self, s: ast.With, ctx_expr: ast.expr) -> list[ir.RStmt]:
        assert isinstance(ctx_expr, ast.Call)
        if s.items[0].optional_vars is not None or not ctx_expr.args:
            raise Unsupported("PY2RS052", "pytest.raises(...) as excinfo / without an exception", s)
        kind = dotted(ctx_expr.args[0]).split(".")[-1]
        if kind not in RAISABLE:
            raise Unsupported(
                "PY2RS024",
                f"pytest.raises({kind}): user exception classes need exception lowering",
                s,
            )
        if any(k.arg == "match" for k in ctx_expr.keywords):
            self.ctx.col.drift(
                "PY2RS053", s, "pytest.raises(match=...): the message is not checked"
            )
        self.push()
        try:
            body = self.block(s.body, after=s.lineno)
        finally:
            self.pop()
        closure = ir.Closure(params=[], body=ir.BlockX(stmts=body, tail=None))
        return [ir.ExprS(ir.rt("assert_raises", _static(kind), closure, ty=UNIT))]

    # -- unittest.TestCase methods -----------------------------------------------------------
    def expr_Call(self, node: ast.Call) -> ir.RExpr:
        f = node.func
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "self":
            return self._unittest(node, f.attr)
        if self._approx(node) is not None:
            raise Unsupported("PY2RS052", "pytest.approx outside an assert", node)
        return super().expr_Call(node)

    def _unittest(self, node: ast.Call, name: str) -> ir.RExpr:
        if name in UNITTEST_ASSERTS:
            text = UNITTEST_ASSERTS[name].format(*[f"__a{i}" for i in range(len(node.args))])
            return self._synth_assert(node, text, node.args)
        if name == "assertAlmostEqual" and len(node.args) == 2:
            places = next((k.value for k in node.keywords if k.arg == "places"), None)
            delta = next((k.value for k in node.keywords if k.arg == "delta"), None)
            if places is not None and not (
                isinstance(places, ast.Constant) and isinstance(places.value, int)
            ):
                raise Unsupported("PY2RS052", "assertAlmostEqual with a computed places", node)
            digits = 7
            if isinstance(places, ast.Constant) and isinstance(places.value, int):
                digits = places.value
            tol = delta if delta is not None else ast.Constant(0.5 * 10.0**-digits)
            approx = ast.Call(
                func=ast.Name(id="approx"),
                args=[node.args[1]],
                keywords=[
                    ast.keyword(arg="abs", value=tol),
                    ast.keyword(arg="rel", value=ast.Constant(0.0)),
                ],
            )
            cmp = ast.Compare(left=node.args[0], ops=[ast.Eq()], comparators=[approx])
            return self._lower_assert(node, cmp)
        if name in ("assertRaises", "assertRaisesRegex") and len(node.args) >= 2:
            kind = dotted(node.args[0]).split(".")[-1]
            if kind not in RAISABLE:
                raise Unsupported(
                    "PY2RS024",
                    f"assertRaises({kind}): user exception classes need exception lowering",
                    node,
                )
            call = ast.Call(func=node.args[1], args=node.args[2:], keywords=[])
            ast.copy_location(call, node)
            body = ir.BlockX(stmts=[ir.ExprS(self.expr(call))], tail=None)
            return ir.rt(
                "assert_raises",
                _static(kind),
                ir.Closure(params=[], body=body),
                ty=UNIT,
            )
        raise Unsupported("PY2RS052", f"unittest method self.{name}()", node)

    def _synth_assert(self, node: ast.Call, template: str, args: list[ast.expr]) -> ir.RExpr:
        """Build `assert <template>` over the call's own argument expressions and lower it."""
        names = {f"__a{i}": a for i, a in enumerate(args)}

        class Fill(ast.NodeTransformer):
            def visit_Name(self, node: ast.Name) -> ast.AST:
                return names.get(node.id, node)

        test = Fill().visit(ast.parse(template, mode="eval").body)
        return self._lower_assert(node, test)

    def _lower_assert(self, node: ast.Call, test: ast.expr) -> ir.RExpr:
        assert_node = ast.Assert(test=test, msg=None)
        ast.copy_location(assert_node, node)
        ast.fix_missing_locations(assert_node)
        stmt = self.st_Assert(assert_node)[0]
        assert isinstance(stmt, ir.ExprS)
        return stmt.expr


# -- driver ------------------------------------------------------------------------------
def _mark_names(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> list[tuple[str, ast.expr]]:
    out = []
    for d in fn.decorator_list:
        parts = _tail(d).split(".")
        if "mark" in parts or parts[-1] in DROPPING_MARKS:
            out.append((parts[-1], d))
    return out


def _fixture_value(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> ast.expr | None:
    """The single expression a simple fixture returns (no parameters, no yield, no I/O)."""
    if isinstance(fn, ast.AsyncFunctionDef) or fn.args.args or fn.args.kwonlyargs:
        return None
    _, body = docstring(fn.body)
    if len(body) == 1 and isinstance(body[0], ast.Return) and body[0].value is not None:
        return body[0].value
    return None


class _Dropped(Exception):
    pass


def _param_rows(
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
) -> tuple[list[list[tuple[str, ast.expr]]], list[str | None]]:
    """The parametrize rows (cartesian product over stacked decorators) as (name, value) lists."""
    tables: list[list[tuple[list[tuple[str, ast.expr]], str | None]]] = []
    for d in fn.decorator_list:
        if not (isinstance(d, ast.Call) and _tail(d).endswith("parametrize") and len(d.args) >= 2):
            continue
        names_node, values = d.args[0], d.args[1]
        if not (isinstance(names_node, ast.Constant) and isinstance(names_node.value, str)):
            raise _Dropped("parametrize argnames are not a literal string")
        names = [n.strip() for n in names_node.value.split(",") if n.strip()]
        if not isinstance(values, ast.List | ast.Tuple):
            raise _Dropped("parametrize values are not a literal list")
        rows = []
        for element in values.elts:
            label = None
            if isinstance(element, ast.Call) and _tail(element).endswith("param"):
                label = next(
                    (
                        k.value.value
                        for k in element.keywords
                        if k.arg == "id" and isinstance(k.value, ast.Constant)
                    ),
                    None,
                )
                if any(k.arg == "marks" for k in element.keywords):
                    raise _Dropped("pytest.param with marks")
                cells = list(element.args)
            elif len(names) == 1:
                cells = [element]
            elif isinstance(element, ast.Tuple | ast.List) and len(element.elts) == len(names):
                cells = list(element.elts)
            else:
                raise _Dropped("parametrize row does not match its argnames")
            if len(cells) != len(names):
                raise _Dropped("parametrize row does not match its argnames")
            rows.append(
                (list(zip(names, cells, strict=True)), str(label) if label is not None else None)
            )
        tables.append(rows)
    if not tables:
        return [[]], [None]
    combos = list(itertools.product(*tables))
    return [[cell for rows, _ in combo for cell in rows] for combo in combos], [
        "-".join(lbl for _, lbl in combo if lbl) or None for combo in combos
    ]


def lower_tests(
    ctx: Ctx, mapper: TypeMapper, tree: ast.Module, path: str, test_module: bool
) -> TestResult:
    out = TestResult()
    fixtures = {
        n.name: n
        for n in tree.body
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and is_fixture(n)
    }
    for node in tree.body:
        if test_module and is_test_function(node):
            assert isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
            _lower_one(ctx, mapper, node, fixtures, path, None, out)
        elif test_module and is_test_class(node):
            assert isinstance(node, ast.ClassDef)
            _lower_class(ctx, mapper, node, fixtures, path, out)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and not is_fixture(node):
            _lower_doctest(ctx, mapper, node, path, out)
    return out


def _lower_class(
    ctx: Ctx, mapper: TypeMapper, cls: ast.ClassDef, fixtures: dict, path: str, out: TestResult
) -> None:
    setup = [m.name for m in cls.body if isinstance(m, ast.FunctionDef) and m.name in SETUP_NAMES]
    for m in cls.body:
        if isinstance(m, ast.FunctionDef | ast.AsyncFunctionDef) and m.name.startswith("test"):
            if setup:
                _drop(
                    ctx,
                    m,
                    f"{snake(cls.name)}_{m.name}",
                    f"{path}::{cls.name}::{m.name}",
                    f"class defines {setup[0]}",
                    path,
                    out,
                )
            else:
                _lower_one(ctx, mapper, m, fixtures, path, cls.name, out)


def _drop(
    ctx: Ctx, node: ast.AST, rust: str, py_id: str, reason: str, path: str, out: TestResult
) -> None:
    out.items.append(todo_item(ctx, "PY2RS052", node, f"test {py_id} dropped: {reason}", "test"))
    ctx.col.drift("PY2RS053", node, f"test.dropped {py_id}: {reason}")
    out.entries.append(
        TestEntry(
            py_id=py_id,
            py_file=path,
            py_line=getattr(node, "lineno", 0),
            rust_name=rust,
            status="dropped",
            reason=reason,
            label=None,
        )
    )


def _lower_one(
    ctx: Ctx,
    mapper: TypeMapper,
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    fixtures: dict,
    path: str,
    cls: str | None,
    out: TestResult,
) -> None:
    base = fn_name(fn.name) if cls is None else f"{snake(cls)}_{fn_name(fn.name)}"
    py_base = f"{path}::{fn.name}" if cls is None else f"{path}::{cls}::{fn.name}"
    try:
        if isinstance(fn, ast.AsyncFunctionDef):
            raise _Dropped("async test")
        marks = [n for n, _ in _mark_names(fn) if n in DROPPING_MARKS]
        if marks:
            raise _Dropped(f"mark {marks[0]}")
        rows, labels = _param_rows(fn)
        params = [
            a.arg
            for a in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs
            if a.arg != "self"
        ]
        bound = {name for row in rows[:1] for name, _ in row}
        needed = [p for p in params if p not in bound]
        for p in needed:
            if p in BUILTIN_FIXTURES:
                raise _Dropped(f"fixture {p}")
            if p not in fixtures or _fixture_value(fixtures[p]) is None:
                raise _Dropped(f"fixture {p} is not a single-expression fixture")
        extra = bound - set(params)
        if extra:
            raise _Dropped(f"parametrize names {sorted(extra)[0]} are not test parameters")
    except _Dropped as why:
        _drop(ctx, fn, base, py_base, str(why), path, out)
        return
    for i, (row, label) in enumerate(zip(rows, labels, strict=True)):
        suffix = f"_case_{i}" if len(rows) > 1 or row else ""
        py_id = f"{py_base}[{i}]" if suffix else py_base
        lets = [(p, _fixture_value(fixtures[p])) for p in needed] + [(n, v) for n, v in row]
        fn_ir, status = _build(ctx, mapper, fn, base + suffix, lets)
        out.items.append(fn_ir)
        out.entries.append(
            TestEntry(
                py_id=py_id,
                py_file=path,
                py_line=fn.lineno,
                rust_name=fn_ir.name,
                status=status,
                reason=None,
                label=label,
            )
        )


def _build(
    ctx: Ctx,
    mapper: TypeMapper,
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    rust: str,
    lets: list[tuple[str, ast.expr | None]],
) -> tuple[ir.Function, str]:
    before = len(ctx.col.todos)
    ana = analyze(fn, {p for p, _ in lets})
    lw = TestLowerer(ctx, mapper, UNIT)
    lw.mutated, lw.hoist, lw.leaky = (
        ana.mutated | {p for p, _ in lets if p in ana.reassigned},
        ana.hoist,
        ana.leaky_for,
    )
    lw.container_mut = ana.method_mut | ana.attr_mut
    stmts: list[ir.RStmt] = []
    with ctx.col.enclosing(rust):
        for name, value in lets:
            assert value is not None
            try:
                stmts += lw.bind(name, lw.expr(value))
            except Unsupported as exc:
                stmts += lw._failed(fn, exc.code, exc.construct, exc.node or fn, exc.hint)
        doc, body = docstring(fn.body)
        stmts += lw.block(body, after=body[0].lineno - 1 if body else fn.lineno)
    decls = [
        ir.Let(ir.PVar(v.rust, True), v.ty if v.ty.name != "?" else None, None)
        for v in lw.hoisted.values()
    ]
    func = ir.Function(
        rust,
        [],
        UNIT,
        decls + stmts,
        doc,
        "",
        attrs=[ir.Attribute("test")],
        span=ir.span_of(fn, ctx.col.file),
    )
    ownership.apply(func)
    return func, "partial" if len(ctx.col.todos) > before else "translated"


def _literal_want(want: str) -> ast.expr | None:
    try:
        node = ast.parse(want.strip(), mode="eval").body
    except SyntaxError:
        return None
    for n in ast.walk(node):
        if not isinstance(
            n,
            ast.Constant
            | ast.List
            | ast.Tuple
            | ast.Dict
            | ast.Set
            | ast.UnaryOp
            | ast.USub
            | ast.Load,
        ):
            return None
    return node


def _lower_doctest(
    ctx: Ctx,
    mapper: TypeMapper,
    fn: ast.FunctionDef | ast.AsyncFunctionDef,
    path: str,
    out: TestResult,
) -> None:
    doc = ast.get_docstring(fn) or ""
    if ">>>" not in doc:
        return
    rust, py_id = f"doctest_{fn_name(fn.name)}", f"{path}::{fn.name} (doctest)"
    body: list[ast.stmt] = []
    try:
        for ex in doctest.DocTestParser().get_examples(doc):
            parsed = ast.parse(ex.source)
            if ex.exc_msg is not None:
                raise _Dropped("doctest expects an exception")
            if len(parsed.body) == 1 and isinstance(parsed.body[0], ast.Expr) and ex.want.strip():
                want = _literal_want(ex.want)
                if want is None:
                    raise _Dropped(f"doctest output is not a literal: {ex.want.strip()[:30]}")
                body.append(
                    ast.Assert(
                        test=ast.Compare(
                            left=parsed.body[0].value, ops=[ast.Eq()], comparators=[want]
                        ),
                        msg=None,
                    )
                )
            else:
                body.extend(parsed.body)
    except (_Dropped, SyntaxError) as why:
        _drop(ctx, fn, rust, py_id, str(why), path, out)
        return
    for node in body:
        ast.fix_missing_locations(node)
        for n in ast.walk(node):
            if isinstance(n, ast.stmt | ast.expr):
                n.lineno, n.end_lineno, n.col_offset, n.end_col_offset = fn.lineno, fn.lineno, 0, 0
    holder = ast.FunctionDef(
        name=rust,
        args=fn.args.__class__(posonlyargs=[], args=[], kwonlyargs=[], kw_defaults=[], defaults=[]),
        body=body or [ast.Pass()],
        decorator_list=[],
        lineno=fn.lineno,
        col_offset=0,
        end_lineno=fn.lineno,
        end_col_offset=0,
    )
    func, status = _build(ctx, mapper, holder, rust, [])
    out.items.append(func)
    out.entries.append(
        TestEntry(
            py_id=py_id,
            py_file=path,
            py_line=fn.lineno,
            rust_name=rust,
            status=status,
            reason=None,
            label=None,
        )
    )
