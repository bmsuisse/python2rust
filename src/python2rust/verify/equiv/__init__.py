"""`verify --level equiv`: does the compiled Rust give the same output as the original Python?

The top rung of the ladder (parse < fmt < check < clippy < test < equiv). For every function whose
signature is JSON-able and has no I/O, the original and the Rust run on the same inputs (doctest
examples, `assert f(...) == ...` cases of sibling test files, generated edge and random values) and
the outputs are compared (see `compare`). Pairs that only differ in presentation go to an
optional judge (see `judge`); without a judge they are `needs-judgement`.

Safety: this is the only place where user Python runs, and only through `runner` in a child
process, only with `--run-python`. This module itself never imports, evaluates or executes the
user's code: it reads source with `ast`, and takes inputs from `ast.literal_eval` of call arguments.
"""

from __future__ import annotations

import ast
import contextlib
import doctest
import json
import os
import random
import re
import shutil
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from python2rust.agent.agents import Backend
from python2rust.verify.check import CheckModule, crate_module_name
from python2rust.verify.equiv.compare import Profile, compare_case, drift_fails, drift_reason
from python2rust.verify.equiv.harness import (
    HarnessPlan,
    PlanFn,
    PlanModel,
    RustSig,
    build_harness,
    find_rust_fn,
    make_workdir,
    rust_models,
)
from python2rust.verify.equiv.judge import PROMPT_VERSION, Judge, JudgeCase, default_cache_dir
from python2rust.verify.equiv.procs import PythonRunner, RustRunner
from python2rust.verify.equiv.types import (
    BOUNDARY_INTS,
    Ty,
    Unsupported,
    compat,
    finite_only,
    fits,
    gen_edges,
    gen_random,
    has_model,
    hypothesis_available,
    hypothesis_strategy,
    parse_ann,
    shrink,
    to_wire,
)

STATUSES = ("passed", "passed-judged", "failed", "needs-judgement", "not-applicable")
_IO_ROOTS = {
    "os",
    "subprocess",
    "socket",
    "requests",
    "httpx",
    "urllib",
    "shutil",
    "pathlib",
    "sqlite3",
    "random",
    "time",
    "uuid",
    "secrets",
    "threading",
    "asyncio",
    "http",
    "smtplib",
    "ftplib",
    "tempfile",
    "multiprocessing",
}
_IO_CALLS = {"open", "input", "exec", "eval", "compile", "__import__"}
_CLOCK_ATTRS = {"now", "utcnow", "today"}
_DOC_CAP, _TEST_CAP = 25, 25
_SLOW_SHRINK_STEPS = 3


@dataclass
class EquivOptions:
    call_timeout: float = 5.0
    memory_mb: int = 1024
    inputs: int = 50
    compare: str = "functional"  # functional | strict
    seed: int = 0
    profile: Profile = field(default_factory=Profile)
    backend: Backend | None = None
    judge_budget: int = 20
    spot_check: int = 0
    accept_judged: bool = False
    # Callers pass the project's old cache path: any non-None value only switches the judge cache on.
    # Entries live outside the project (`judge.default_cache_dir()`), MAC-signed.
    judge_cache: Path | None = None
    judge_reconfirm: bool = False  # a cached `same` is asked again (apply sets this)
    python_path: list[str] = field(default_factory=list)
    use_hypothesis: bool = True
    deps_from: str | None = None
    offline: bool = False
    timeout: float = 300
    target_dir: str | None = None

    @property
    def judged_accepted(self) -> bool:
        """Judged passes count: `--accept-judged`, or `accept_judged = true` in the user's TOML."""
        return self.accept_judged or self.profile.accept_judged


# --- analysis (source text only) ----------------------------------------------------------------


@dataclass
class FnPlan:
    name: str
    node: ast.FunctionDef
    params: list[Ty]
    param_names: list[str]
    ret: Ty
    rsig: RustSig
    key: str
    module: str
    py_source: str


@dataclass
class ModelPlan:
    name: str
    kind: str  # pydantic | dataclass
    fields: list[tuple[str, Ty, bool]]  # (name, type, has default)
    key: str
    rust_ok: str | None  # reason the Rust struct cannot be round-tripped


def _io_reason(node: ast.FunctionDef) -> str | None:
    for n in ast.walk(node):
        if isinstance(n, ast.Name) and n.id in _IO_CALLS and isinstance(n.ctx, ast.Load):
            return f"uses {n.id}()"
        if isinstance(n, ast.Attribute):
            root = n
            while isinstance(root, ast.Attribute):
                root = root.value
            if isinstance(root, ast.Name) and root.id in _IO_ROOTS:
                return f"uses {root.id} (I/O or non-deterministic)"
            if n.attr in _CLOCK_ATTRS:
                return f"reads the clock ({n.attr})"
    return None


def _decorator_name(d: ast.expr) -> str:
    target = d.func if isinstance(d, ast.Call) else d
    return ast.unparse(target)


def analyze_function(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    source: str,
    rust: str,
    module: str,
    models: set[str] | frozenset[str],
) -> FnPlan | str:
    """A plan for comparing this function, or the reason it is `not-applicable`."""
    if isinstance(node, ast.AsyncFunctionDef):
        return "async function"
    a = node.args
    if a.vararg or a.kwarg:
        return "takes *args/**kwargs (no fixed JSON signature)"
    if a.kwonlyargs:
        return "has keyword-only parameters"
    if any(
        _decorator_name(d) not in ("cache", "lru_cache", "functools.cache", "functools.lru_cache")
        for d in node.decorator_list
    ):
        return f"decorated with @{_decorator_name(node.decorator_list[0])}"
    if why := _io_reason(node):
        return why
    names = [x.arg for x in [*a.posonlyargs, *a.args]]
    try:
        params = [parse_ann(x.annotation, models) for x in [*a.posonlyargs, *a.args]]
        ret = parse_ann(node.returns, models)
        if any(has_model(t) for t in [*params, ret]):
            raise Unsupported("model-typed parameter or result (covered by the model round trip)")
        rsig = find_rust_fn(rust, node.name)
        if not rsig.is_pub:
            raise Unsupported("the Rust function is not pub")
        if len(rsig.params) != len(params):
            raise Unsupported(f"Rust takes {len(rsig.params)} parameter(s), Python {len(params)}")
        for (pname, rty), pty in zip(rsig.params, params, strict=True):
            if why := compat(pty, rty):
                raise Unsupported(f"parameter {pname}: {why}")
        rret = rsig.ret.args[0] if rsig.ret.kind == "result" else rsig.ret
        if why := compat(ret, rret):
            raise Unsupported(f"return type: {why}")
    except Unsupported as exc:
        return str(exc)
    seg = ast.get_source_segment(source, node) or node.name
    return FnPlan(node.name, node, params, names, ret, rsig, f"{module}::{node.name}", module, seg)


def _is_model_class(node: ast.ClassDef) -> str | None:
    if any(ast.unparse(b).split(".")[-1] == "BaseModel" for b in node.bases):
        return "pydantic"
    if any(_decorator_name(d).split(".")[-1] == "dataclass" for d in node.decorator_list):
        return "dataclass"
    return None


def _has_default(value: ast.expr | None) -> bool:
    if value is None:
        return False
    if isinstance(value, ast.Call) and ast.unparse(value.func).split(".")[-1] == "Field":
        kws = {k.arg for k in value.keywords}
        if value.args:
            first = value.args[0]
            return not (isinstance(first, ast.Constant) and first.value is ...)
        return bool(kws & {"default", "default_factory"})
    return True


def analyze_models(tree: ast.Module, rust: str, module: str) -> dict[str, ModelPlan | str]:
    classes = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef) and _is_model_class(n)}
    rs = rust_models(rust)
    out: dict[str, ModelPlan | str] = {}
    for name, node in classes.items():
        fields: list[tuple[str, Ty, bool]] = []
        try:
            for st in node.body:
                if isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name):
                    if "ClassVar" in ast.unparse(st.annotation):
                        continue
                    fields.append(
                        (
                            st.target.id,
                            parse_ann(st.annotation, set(classes)),
                            _has_default(st.value),
                        )
                    )
        except Unsupported as exc:
            out[name] = f"field type: {exc}"
            continue
        why = None
        if name not in rs:
            why = "no Rust struct of that name"
        elif not rs[name]:
            why = "the Rust struct does not derive both Serialize and Deserialize"
        kind = _is_model_class(node) or "dataclass"
        out[name] = ModelPlan(name, kind, fields, f"model:{module}::{name}", why)
    return out


# --- inputs -------------------------------------------------------------------------------------


def _literal_calls(tree: ast.AST, fname: str, names: list[str]) -> list[list[Any]]:
    """Argument lists of calls `fname(<literals>)` found in `tree`, via ast.literal_eval only."""
    out: list[list[Any]] = []
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == fname):
            continue
        try:
            args = [ast.literal_eval(x) for x in n.args]
            kw = {k.arg: ast.literal_eval(k.value) for k in n.keywords if k.arg}
        except ValueError, TypeError, SyntaxError, MemoryError, RecursionError:
            continue
        if len(n.keywords) != len(kw) or any(k not in names for k in kw):
            continue
        rest = names[len(args) :]
        if any(r not in kw for r in rest) or len(args) > len(names):
            continue
        out.append([*args, *(kw[r] for r in rest)])
    return out


def doc_cases(tree: ast.Module, plan: FnPlan) -> list[list[Any]]:
    """Call arguments from doctest examples in any docstring of the module."""
    cases: list[list[Any]] = []
    parser = doctest.DocTestParser()
    for n in ast.walk(tree):
        if isinstance(n, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            doc = ast.get_docstring(n, clean=False)
            if not doc or ">>>" not in doc:
                continue
            for ex in parser.get_examples(doc):
                try:
                    sub = ast.parse(ex.source)
                except SyntaxError:
                    continue
                cases += _literal_calls(sub, plan.name, plan.param_names)
    return cases


def test_file_cases(py_path: Path, plan: FnPlan) -> list[list[Any]]:
    """Arguments of `assert f(<literals>) == <literal>` in sibling test files."""
    stem, here = py_path.stem, py_path.parent
    files = [
        d / n
        for d in (here, here / "tests", here.parent / "tests")
        for n in (f"test_{stem}.py", f"{stem}_test.py")
    ]
    cases: list[list[Any]] = []
    for f in files:
        try:
            tree = ast.parse(f.read_text(encoding="utf-8"))
        except OSError, SyntaxError, ValueError:
            continue
        for n in ast.walk(tree):
            if (
                isinstance(n, ast.Assert)
                and isinstance(n.test, ast.Compare)
                and len(n.test.ops) == 1
                and isinstance(n.test.ops[0], ast.Eq)
            ):
                sides = [n.test.left, n.test.comparators[0]]
                cases += [c for s in sides for c in _literal_calls(s, plan.name, plan.param_names)]
    return cases


def _key(args: list[Any]) -> str:
    return json.dumps(to_wire(args), sort_keys=True, default=str)


def build_cases(
    plan: FnPlan, doc: list[tuple[str, list[list[Any]]]], opts: EquivOptions
) -> list[tuple[str, list[Any]]]:
    """Ordered, de-duplicated (source, args): doctests, test files, edges, random, int probes."""
    out: list[tuple[str, list[Any]]] = []
    seen: set[str] = set()

    def add(source: str, args: list[Any]) -> bool:
        if not fits_all(plan.params, args) or (k := _key(args)) in seen:
            return False
        seen.add(k)
        out.append((source, args))
        return True

    for source, items in doc:
        for args in items:
            add(source, args)
    if not plan.params:
        add("generated", [])
        return out
    rng = random.Random(f"{opts.seed}:{plan.name}")
    edges = [gen_edges(t) for t in plan.params]
    typical = [e[min(2, len(e) - 1)] if e else None for e in edges]
    gen = 0
    limit = max(opts.inputs // 2, 1)
    for i, e in enumerate(edges):  # one edge value at a time, the others typical
        for v in e:
            if gen < limit and add("edge", [*typical[:i], v, *typical[i + 1 :]]):
                gen += 1
    for k in range(max(map(len, edges))):  # then all parameters at an edge together
        if gen < limit and add("edge", [e[(k + j) % len(e)] for j, e in enumerate(edges)]):
            gen += 1
    tries = 0
    while gen < opts.inputs and tries < opts.inputs * 20:
        tries += 1
        if add("generated", [gen_random(t, rng) for t in plan.params]):
            gen += 1
    for i, t in enumerate(plan.params):  # past-i64 probes: reported as overflow drift, not noise
        if t[0] == "int":
            for v in BOUNDARY_INTS:
                add("probe", [*typical[:i], v, *typical[i + 1 :]])
    return out


def fits_all(tys: list[Ty], args: list[Any]) -> bool:
    return len(tys) == len(args) and all(fits(t, a) for t, a in zip(tys, args, strict=True))


# --- running one function -----------------------------------------------------------------------


@dataclass
class Ctx:
    opts: EquivOptions
    py: PythonRunner
    rs: RustRunner
    judge: Judge | None
    would_send: list[dict[str, Any]]
    judged: list[dict[str, Any]]
    spot_pool: list[JudgeCase]
    file: str


def _brief(reply: dict[str, Any]) -> Any:
    post = {"args_after": to_wire(reply["args_after"])} if "args_after" in reply else {}
    if "ok" in reply:
        return {"ok": to_wire(reply["ok"]), **post}
    if "err" in reply:
        return {"err": reply["err"], **({"msg": reply["msg"]} if "msg" in reply else {}), **post}
    return {k: v for k, v in reply.items()}


def _result(status: str, reason: str | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "equiv": status,
        "equiv_reason": reason,
        "equiv_inputs": 0,
        "equiv_counterexample": None,
        "equiv_drift": [],
        "equiv_skipped": {},
        **extra,
    }


def _counter(args: list[Any], py: dict, rs: dict, diffs: list, shrunk: bool, **x: Any) -> dict:
    return {
        "args": to_wire(args),
        "python": _brief(py),
        "rust": _brief(rs),
        "diff": [{k: v for k, v in d.items() if k != "soft"} for d in diffs[:5]],
        "shrunk": shrunk,
        **x,
    }


def run_function(plan: FnPlan, doc: list[tuple[str, list[list[Any]]]], ctx: Ctx) -> dict[str, Any]:
    opts, prof = ctx.opts, ctx.opts.profile
    strict = opts.compare == "strict"
    compared = 0
    skipped: Counter[str] = Counter()

    observe = [i for i, (_, t) in enumerate(plan.rsig.params) if t.has_shared]
    observations = [(i, plan.params[i]) for i in observe]

    def evaluate(args: list[Any]) -> tuple[dict, dict, Any]:
        wire = to_wire(args)
        py = (
            ctx.py.call(plan.name, wire, observe=observe)
            if observe
            else ctx.py.call(plan.name, wire)
        )
        rs = ctx.rs.call(plan.key, wire)
        result = compare_case(args, py, rs, plan.ret, plan.name, prof, strict=strict,
                              observations=observations)  # fmt: skip
        return py, rs, result

    def is_failure(res: Any) -> bool:
        return res.kind == "hard" or drift_fails(res, prof)

    soft: dict[str, tuple[list[Any], dict, dict, list]] = {}
    drift: list[dict[str, Any]] = []
    failing: tuple[list[Any], dict, dict, Any] | None = None
    for _source, args in build_cases(plan, doc, opts):
        py, rs, res = evaluate(args)
        if res.kind == "skip":
            skipped[res.reason] += 1
            continue
        compared += 1
        if res.kind == "drift":
            drift.append(
                {
                    "args": to_wire(args),
                    "python": _brief(py),
                    "rust": _brief(rs),
                    "kind": res.reason,
                }
            )
        if is_failure(res):
            failing = (args, py, rs, res)
            break
        if res.kind == "soft":
            soft.setdefault(_key(args), (args, py, rs, res.diffs))
    shrunk = False
    if failing is None and opts.use_hypothesis and plan.params and hypothesis_available():
        tally = [0]
        found = _hypothesis_search(plan.params, evaluate, is_failure, opts.inputs, tally)
        compared += tally[0]
        if found is not None:
            failing, shrunk = found, True
    if failing is not None:
        args, py, rs, res = failing
        if not shrunk:
            slow = [
                0
            ]  # a Rust call that times out or blows the memory cap costs seconds: give up early

            def still(trial: list[Any]) -> bool:
                if slow[0] >= _SLOW_SHRINK_STEPS:
                    return False
                _py, rs_reply, res = evaluate(trial)
                slow[0] += any(k in rs_reply for k in ("__timeout__", "__memory__", "__output__"))
                return is_failure(res)

            small = shrink(plan.params, args, still)
            if small != args:
                py, rs, res = evaluate(small)
                args, shrunk = small, True
        out = _result(
            "failed",
            drift_reason(res, prof)
            if res.kind == "drift"
            else res.reason or (f"{res.diffs[0]['kind']} differs" if res.diffs else "differs"),
            equiv_inputs=compared,
            equiv_counterexample=_counter(args, py, rs, res.diffs, shrunk),
            equiv_drift=drift[:5],
            equiv_skipped=dict(skipped),
        )
        return out
    if compared == 0:
        why = ", ".join(f"{k} ({v}x)" for k, v in skipped.most_common(3)) or "no inputs"
        return _result("not-applicable", f"no input could be compared: {why}")
    base = {"equiv_inputs": compared, "equiv_drift": drift[:5], "equiv_skipped": dict(skipped)}
    if not soft:
        return {**_result("passed"), **base}
    return {**_judge_soft(plan, list(soft.values()), ctx), **base}


def _hypothesis_search(
    params: list[Ty], evaluate: Any, is_failure: Any, n: int, tally: list[int]
) -> Any:
    from hypothesis import HealthCheck, Phase, find, settings
    from hypothesis import strategies as st
    from hypothesis.errors import NoSuchExample

    strat = st.tuples(*(hypothesis_strategy(t) for t in params))

    def condition(values: tuple[Any, ...]) -> bool:
        args = list(values)
        res = evaluate(args)[2]
        tally[0] += res.kind != "skip"
        return is_failure(res)

    cfg = settings(
        max_examples=max(n, 1),
        database=None,
        derandomize=True,
        deadline=None,
        suppress_health_check=list(HealthCheck),
        phases=[Phase.generate, Phase.shrink],
    )
    try:
        best = find(strat, condition, settings=cfg)
    except NoSuchExample:
        return None
    args = list(best)
    py, rs, res = evaluate(args)
    return args, py, rs, res


PER_KIND = 2  # distinct soft cases judged per kind of difference (the judge works on samples)


def _representatives(cases: list[tuple]) -> list[tuple]:
    """The simplest few cases of each difference kind: what is sent (or would be sent) to a judge."""
    groups: dict[tuple[str, ...], list[tuple]] = {}
    for c in sorted(cases, key=lambda c: len(_key(c[0]))):
        groups.setdefault(tuple(sorted({d["kind"] for d in c[3]})), []).append(c)
    return [c for g in groups.values() for c in g[:PER_KIND]]


def _judge_soft(plan: FnPlan, cases: list[tuple], ctx: Ctx) -> dict[str, Any]:
    """Cases that differ only in presentation: judge them, or list them as needs-judgement."""
    picked = _representatives(cases)

    def case_of(c: tuple) -> JudgeCase:
        a, py, rs, diffs = c
        return JudgeCase(
            plan.name,
            plan.py_source,
            plan.rsig.text,
            to_wire(a),
            _brief(py).get("ok", _brief(py)),
            _brief(rs).get("ok", _brief(rs)),
            [{k: v for k, v in d.items() if k != "soft"} for d in diffs],
        )

    judge_cases = [case_of(c) for c in picked]
    first = judge_cases[0]

    def shown(jc: JudgeCase, **extra: Any) -> dict[str, Any]:
        return {
            "args": jc.args,
            "python": jc.python_output,
            "rust": jc.rust_output,
            "diff": jc.diff,
            **extra,
        }

    if ctx.judge is None:
        for jc in judge_cases[: max(ctx.opts.judge_budget, 1)]:
            ctx.would_send.append({"file": ctx.file, "function": jc.function, **shown(jc)})
        return _result(
            "needs-judgement",
            f"{len(cases)} output(s) differ only in presentation ({first.diff[0]['kind']}); "
            "no judge configured",
            equiv_counterexample={**shown(first), "shrunk": False},
        )
    confirmed: list[dict[str, Any]] = []
    for jc in judge_cases:
        r = ctx.judge.judge(jc)
        entry = {
            "file": ctx.file,
            "function": jc.function,
            **shown(jc),
            "reason": r.reason,
            "confidence": r.confidence,
            "confirmed": r.confirmed,
            "cached": r.cached,
        }
        if r.verdict == "different":
            return _result(
                "failed",
                f"judge: {r.reason}",
                equiv_counterexample={**shown(jc), "shrunk": False, "judge_reason": r.reason},
            )
        if r.verdict != "same":
            return _result(
                "needs-judgement",
                f"judge could not rule: {r.reason}",
                equiv_counterexample={**shown(jc), "shrunk": False},
            )
        confirmed.append(entry)
        ctx.spot_pool.append(jc)
    ctx.judged.extend(confirmed)
    return _result(
        "passed-judged",
        f"{len(cases)} presentation-level difference(s); the judge ruled `same` on "
        f"{len(confirmed)} representative case(s)",
    )


# --- models -------------------------------------------------------------------------------------


def _payload_value(ty: Ty, rng: random.Random, models: dict[str, ModelPlan], depth: int = 0) -> Any:
    k = ty[0]
    if k == "model":
        return _payload(models[ty[1]], rng, models, depth + 1)
    if k == "opt":
        return None if rng.random() < 0.2 else _payload_value(ty[1], rng, models, depth)
    if k in ("list", "tuplev"):
        return [_payload_value(ty[1], rng, models, depth + 1) for _ in range(rng.choice([0, 1, 2]))]
    if k == "tuple":
        return [_payload_value(t, rng, models, depth + 1) for t in ty[1]]
    if k == "dict":
        return {
            rng.choice("abc"): _payload_value(ty[1], rng, models, depth + 1)
            for _ in range(rng.choice([0, 1, 2]))
        }
    for _ in range(20):
        v = gen_random(ty, rng)
        if finite_only(ty, v):
            return v
    return gen_edges(ty)[0]


def _payload(
    plan: ModelPlan,
    rng: random.Random,
    models: dict[str, ModelPlan],
    depth: int = 0,
    omit_defaults: bool = False,
) -> dict[str, Any]:
    if depth > 3:
        return {}
    return {
        n: _payload_value(t, rng, models, depth)
        for n, t, dflt in plan.fields
        if not (omit_defaults and dflt)
    }


def model_payloads(
    plan: ModelPlan, models: dict[str, ModelPlan], opts: EquivOptions
) -> list[tuple[str, Any]]:
    rng = random.Random(f"{opts.seed}:{plan.name}")
    out: list[tuple[str, Any]] = [
        ("valid", _payload(plan, rng, models)) for _ in range(min(opts.inputs, 8))
    ]
    out.append(("defaults", _payload(plan, rng, models, omit_defaults=True)))
    required = [n for n, _, dflt in plan.fields if not dflt]
    full = _payload(plan, rng, models)
    for n in required[:3]:
        out.append(("missing-field", {k: v for k, v in full.items() if k != n}))
    if plan.fields:
        first = plan.fields[0]
        bad: Any = "x" if first[1][0] in ("list", "tuple", "tuplev", "dict", "model") else [1, 2]
        out.append(("wrong-type", {**full, first[0]: bad}))
    out.append(("extra-field", {**full, "__extra__": 1}))
    return out


def run_model(plan: ModelPlan, models: dict[str, ModelPlan], ctx: Ctx) -> dict[str, Any]:
    if plan.rust_ok:
        return _result("not-applicable", plan.rust_ok)
    compared = 0
    for source, payload in model_payloads(plan, models, ctx.opts):
        py = ctx.py.model(plan.name, payload)
        if py.get("err") == "no-pydantic":
            return _result("not-applicable", "pydantic is not importable in the runner")
        rs = ctx.rs.call(plan.key, [payload])
        res = compare_case(
            [payload],
            py,
            rs,
            ("any",),
            plan.name,
            ctx.opts.profile,
            strict=ctx.opts.compare == "strict",
        )
        if res.kind == "skip":
            continue
        compared += 1
        if (
            res.kind == "hard"
            or drift_fails(res, ctx.opts.profile)
            or (res.kind == "soft" and ctx.judge is None)
        ):
            why = res.diffs[0]["kind"] if res.diffs else res.reason
            status = "failed" if res.kind != "soft" else "needs-judgement"
            return _result(
                status,
                f"{source} payload: {why}",
                equiv_inputs=compared,
                equiv_counterexample=_counter([payload], py, rs, res.diffs, False),
            )
        if res.kind == "soft":
            return _result(
                "needs-judgement",
                f"{source} payload differs in presentation only",
                equiv_inputs=compared,
                equiv_counterexample=_counter([payload], py, rs, res.diffs, False),
            )
    if compared == 0:
        return _result("not-applicable", "no payload could be compared")
    return {**_result("passed"), "equiv_inputs": compared}


# --- the rung -----------------------------------------------------------------------------------


def _scratch_copy(work: Path, module: CheckModule, i: int) -> str:
    if os.path.isfile(module.name):
        return str(Path(module.name).resolve())
    p = work / f"user_m{i:03d}.py"
    p.write_text(module.python or "", encoding="utf-8")
    return str(p)


def _set(fn: dict[str, Any], res: dict[str, Any], accept_judged: bool) -> None:
    fn.update({k: res[k] for k in res if k.startswith("equiv")})
    st = res["equiv"]
    rung = {
        "passed": "pass",
        "passed-judged": "pass" if accept_judged else "judged",
        "failed": "fail",
        "needs-judgement": "unverified",
        "not-applicable": "skipped",
    }[st]
    fn["rungs"]["equiv"] = rung
    lower = [r for k, r in fn["rungs"].items() if k != "equiv"]
    if rung == "pass" and all(r in ("pass", "skipped") for r in lower):
        fn["highest_rung"] = "equiv"


def _not_run(fn: dict[str, Any], why: str) -> None:
    fn.update(_result("not-applicable", why))
    fn["rungs"]["equiv"] = "skipped"


def _plan_for(
    fn: dict[str, Any], u: Any, mod: str, top: dict[str, Any], model_names: set[str]
) -> FnPlan | str:
    """A plan for comparing the function (a ladder verdict entry), or why it is `not-applicable`."""
    rungs = fn["rungs"]
    if rungs.get("check") != "pass":
        return f"did not pass cargo check ({rungs.get('check')})"
    if not fn["has_item"] or fn["has_todo"]:
        return "no translated Rust function (missing or todo!())"
    if fn["function"] not in top:
        return "method or nested function (needs an instance)"
    return analyze_function(
        top[fn["function"]], u.module.python or "", u.module.rust, mod, model_names
    )


def static_applicability(module: CheckModule, fl: dict[str, Any], function: str) -> str | None:
    """None when `function` can be compared with the Python (a pure, module-level function with a
    JSON-able signature), else the reason it cannot. Reads the sources only; nothing is executed.

    `fl` is the module's ladder verdict (`has_item`, `has_todo` and the `check` rung of its functions).
    """
    from python2rust.verify.ladder import Unit

    fn = next((f for f in fl["functions"] if f["function"] == function), None)
    if fn is None:
        return "function not found"
    tree = None
    with contextlib.suppress(SyntaxError):
        tree = ast.parse(module.python or "")
    top = {
        n.name: n
        for n in (tree.body if tree else [])
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
    }
    mod = crate_module_name([module], 0)
    models = set(analyze_models(tree, module.rust, mod)) if tree else set()
    plan = _plan_for(fn, Unit(module), mod, top, models)
    return plan if isinstance(plan, str) else None


def run_equiv(
    units: list[Any],
    files: list[dict[str, Any]],
    opts: EquivOptions,
    only: str | None = None,
    only_file: int | None = None,
) -> dict[str, Any]:
    """Fill in the equiv fields of every function in `files`; returns the document-level parts.

    `units` are `ladder.Unit`s aligned with `files`. `only` restricts the run to one function and
    `only_file` to the file at that index (used by `apply`: the other files are in the crate so
    that `use crate::...` resolves, but are not compared).
    """
    work = make_workdir()
    try:
        return _run(units, files, opts, only, only_file, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _run(
    units: list[Any],
    files: list[dict[str, Any]],
    opts: EquivOptions,
    only: str | None,
    only_file: int | None,
    work: Path,
) -> dict[str, Any]:
    notes: list[str] = []
    judge = (
        Judge(
            opts.backend,
            profile=opts.profile.to_dict(),
            cache_dir=default_cache_dir() if opts.judge_cache is not None else None,
            budget=opts.judge_budget,
            reconfirm_same=opts.judge_reconfirm,
            model=getattr(opts.backend, "model", ""),
        )
        if opts.backend is not None and opts.compare != "strict"
        else None
    )
    would_send: list[dict[str, Any]] = []
    judged: list[dict[str, Any]] = []
    spot_pool: list[JudgeCase] = []
    plans: dict[int, dict[str, FnPlan]] = {}
    mplans: dict[int, dict[str, ModelPlan]] = {}
    trees: dict[int, ast.Module] = {}
    modules = [u.module for u in units]
    harness = HarnessPlan()
    for i, (u, fl) in enumerate(zip(units, files, strict=True)):
        mod = crate_module_name(modules, i)
        harness.modules.append(mod)
        if re.search(r"\bpub fn py2rs_module_init\s*\(\s*\)", u.module.rust):
            harness.init_calls.append(f"{mod}::py2rs_module_init")
        tree = None
        with contextlib.suppress(SyntaxError):
            tree = ast.parse(u.module.python or "")
        top = {
            n.name: n
            for n in (tree.body if tree else [])
            if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
        }
        model_defs = analyze_models(tree, u.module.rust, mod) if tree else {}
        model_names = {n for n in model_defs}
        plans[i], mplans[i] = {}, {}
        if tree is not None:
            trees[i] = tree
        for fn in fl["functions"]:
            if fn["kind"] != "function" or (only is not None and fn["function"] != only):
                continue
            if only_file is not None and i != only_file:
                continue
            name = fn["function"]
            plan = _plan_for(fn, u, mod, top, model_names)
            if isinstance(plan, str):
                _not_run(fn, plan)
            else:
                plans[i][name] = plan
                harness.fns.append(
                    PlanFn(
                        plan.key,
                        mod,
                        plan.rsig.ident,
                        [t for _, t in plan.rsig.params],
                        plan.rsig.ret,
                    )
                )
        if only is None:
            fl["models"] = []
            for name, m in model_defs.items():
                if isinstance(m, str):
                    fl["models"].append({"model": name, **_result("not-applicable", m)})
                else:
                    mplans[i][name] = m
                    if m.rust_ok is None:
                        harness.models.append(PlanModel(m.key, f"{mod}::{name}"))
    results: dict[tuple[int, str], dict[str, Any]] = {}
    mresults: dict[tuple[int, str], dict[str, Any]] = {}
    limits = {"as": False}
    if harness.fns or harness.models:
        build = build_harness(
            modules,
            harness,
            work,
            deps_from=opts.deps_from,
            offline=opts.offline,
            timeout=opts.timeout,
            target_dir=opts.target_dir,
        )
        if build.exe is None:
            why = f"the comparison harness did not build: {build.error}"
            for i, p in plans.items():
                for name in p:
                    results[(i, name)] = _result("not-applicable", why)
            for i, mp in mplans.items():
                for name in mp:
                    mresults[(i, name)] = _result("not-applicable", why)
        else:
            rs = RustRunner(
                build.exe, timeout=opts.call_timeout, cwd=work, memory_mb=opts.memory_mb
            )
            try:
                for i, u in enumerate(units):
                    if not plans[i] and not any(m.rust_ok is None for m in mplans[i].values()):
                        continue
                    limits = _run_module(
                        i,
                        u,
                        plans[i],
                        mplans[i],
                        trees.get(i),
                        opts,
                        work,
                        rs,
                        judge,
                        would_send,
                        judged,
                        spot_pool,
                        files[i]["file"],
                        results,
                        mresults,
                        limits,
                    )
            finally:
                rs.close()
    for (i, name), res in results.items():
        _set(
            next(f for f in files[i]["functions"] if f["function"] == name),
            res,
            opts.judged_accepted,
        )
    for (i, name), res in mresults.items():
        files[i]["models"].append({"model": name, **res})
    if only is None:
        for fl in files:
            _file_rung(fl, opts.judged_accepted)
    return _doc_part(opts, judge, would_send, judged, spot_pool, limits, notes)


def _run_module(
    i,
    u,
    plans,
    mplans,
    tree,
    opts,
    work,
    rs,
    judge,
    would_send,
    judged,
    spot_pool,
    fname,
    results,
    mresults,
    limits,
):
    py_path = _scratch_copy(work, u.module, i)
    sig = {n: {"params": [list(t) for t in p.params], "ret": list(p.ret)} for n, p in plans.items()}
    models = {
        n: {"kind": m.kind, "fields": [[a, list(b), c] for a, b, c in m.fields]}
        for n, m in mplans.items()
    }
    extra = [
        str(Path(py_path).parent),
        *os.environ.get("PYTHONPATH", "").split(os.pathsep),
        *opts.python_path,
    ]
    runner = PythonRunner(
        py_path,
        sig,
        models,
        timeout=opts.call_timeout,
        memory_mb=opts.memory_mb,
        cwd=work,
        extra_path=[p for p in extra if p],
    )
    info = runner.start()
    try:
        if "ok" not in info:
            detail = info.get("kind") or info.get("err") or "runner failed"
            why = f"the Python module could not be loaded: {detail}: {info.get('msg', info)}"
            for n in plans:
                results[(i, n)] = _result("not-applicable", why)
            for n in mplans:
                mresults[(i, n)] = _result("not-applicable", why)
            return limits
        limits = info.get("limits", limits)
        ctx = Ctx(opts, runner, rs, judge, would_send, judged, spot_pool, fname)
        for n, plan in plans.items():
            if n in info.get("missing", []):
                results[(i, n)] = _result(
                    "not-applicable", "the function is not defined at import time"
                )
                continue
            doc_items: list[tuple[str, list[list[Any]]]] = []
            if tree is not None:
                doc_items.append(("doctest", doc_cases(tree, plan)[:_DOC_CAP]))
                doc_items.append(("test", test_file_cases(Path(py_path), plan)[:_TEST_CAP]))
            results[(i, n)] = run_function(plan, doc_items, ctx)
        for n, m in mplans.items():
            if m.rust_ok is None and tree is not None:
                mresults[(i, n)] = run_model(m, mplans, ctx)
            elif m.rust_ok is not None:
                mresults[(i, n)] = _result("not-applicable", m.rust_ok)
        return limits
    finally:
        runner.close()


def _file_rung(fl: dict[str, Any], accept_judged: bool) -> None:
    funcs = [f for f in fl["functions"] if f["kind"] == "function"]
    stats = [f.get("equiv") for f in funcs] + [m["equiv"] for m in fl.get("models", [])]
    n = Counter(s for s in stats if s)
    if n["failed"]:
        status, detail = "fail", f"{n['failed']} function(s)/model(s) differ from the Python"
    elif n["needs-judgement"]:
        status, detail = "unverified", f"{n['needs-judgement']} need judgement (no judge verdict)"
    elif n["passed-judged"] and not accept_judged:
        status, detail = (
            "unverified",
            (
                f"{n['passed-judged']} passed only by the judge (rerun with --accept-judged to accept)"
            ),
        )
    elif n["passed"] or n["passed-judged"]:
        status, detail = "pass", f"{n['passed'] + n['passed-judged']} equivalent"
    else:
        status, detail = "skipped", "no function was applicable to equivalence testing"
    fl["rungs"]["equiv"] = {"status": status, "errors": n["failed"], "detail": detail}


def _doc_part(
    opts: EquivOptions,
    judge: Judge | None,
    would_send: list,
    judged: list,
    spot_pool: list[JudgeCase],
    limits: dict,
    notes: list[str],
) -> dict[str, Any]:
    spot: dict[str, Any] = {
        "requested": opts.spot_check,
        "sampled": 0,
        "disagreements": 0,
        "estimated_false_pass_rate": None,
        "reason": None,
    }
    if opts.spot_check:
        if judge is None:
            spot["reason"] = "no judge backend configured"
        elif not spot_pool:
            spot["reason"] = "no judged passes to sample"
        else:
            sample = random.Random(opts.seed).sample(
                spot_pool, min(opts.spot_check, len(spot_pool))
            )
            bad = sum(judge.spot_check(c).verdict != "same" for c in sample)
            spot.update(
                sampled=len(sample),
                disagreements=bad,
                estimated_false_pass_rate=round(bad / len(sample), 3),
            )
    # off: strict mode never asks; dry-run: nothing is sent, leftovers are listed
    mode = "on" if judge is not None else "off" if opts.compare == "strict" else "dry-run"
    return {
        "equiv": {
            "compare": opts.compare,
            "inputs_per_function": opts.inputs,
            "seed": opts.seed,
            "hypothesis": opts.use_hypothesis and hypothesis_available(),
            "profile": opts.profile.to_dict(),
            "limits": {
                "call_timeout_s": opts.call_timeout,
                "memory_mb": opts.memory_mb,
                "memory_limit": "rlimit" if limits.get("as") else "rss-watchdog",
            },
            "judge": {
                "mode": mode,
                "backend": getattr(opts.backend, "name", None),
                "model": getattr(opts.backend, "model", None),
                "prompt_version": PROMPT_VERSION,
                "budget": opts.judge_budget,
                "calls": judge.calls_used if judge else 0,
                "cache_hits": judge.cache_hits if judge else 0,
                "would_send": would_send,
            },
            "notes": notes,
        },
        "judged": judged,
        "spot_check": spot,
    }


# --- summary and apply --------------------------------------------------------------------------


def summary_fields(files: list[dict[str, Any]]) -> dict[str, Any]:
    """Headline numbers. `equivalent_by_rules` never includes judged passes."""
    funcs = [f for fl in files for f in fl["functions"] if f["kind"] == "function"]
    models = [m for fl in files for m in fl.get("models", [])]
    ran = [f for f in funcs if "equiv" in f]
    if not ran:
        return {
            k: None
            for k in (
                "equivalent_by_rules",
                "functionally_equivalent",
                "functions_equiv_applicable",
                "functions_equiv_failed",
                "functions_equiv_needs_judgement",
                "functions_equiv_not_applicable",
                "equiv_drift_findings",
                "models_equiv_passed",
                "models_equiv_total",
            )
        }
    n = Counter(f["equiv"] for f in ran)
    by_rules = n["passed"]
    return {
        "equivalent_by_rules": by_rules,
        "functionally_equivalent": by_rules + n["passed-judged"],
        "functions_equiv_applicable": len(ran) - n["not-applicable"],
        "functions_equiv_failed": n["failed"],
        "functions_equiv_needs_judgement": n["needs-judgement"],
        "functions_equiv_not_applicable": n["not-applicable"],
        "equiv_drift_findings": sum(len(f["equiv_drift"]) for f in ran),
        "models_equiv_passed": sum(m["equiv"] == "passed" for m in models),
        "models_equiv_total": len(models),
    }


def apply_decision(
    eq: dict[str, Any],
    *,
    needs_review: bool,
    acked: bool,
    comparable: bool = False,
    accept_judged: bool = False,
) -> tuple[str, str | None]:
    """How `apply` treats an equiv result: (accepted | failed | unverified, reason).

    A rules-level pass is always accepted; a judged pass is `unverified` unless `accept_judged`
    (`--accept-judged` or `[equivalence] accept_judged = true`; `eq["accept_judged"]` carries it
    from `equiv_for_function`) and, for a TODO flagged needs_review, an explicit `--ack-review`
    names it (the ack alone also accepts it: it is the per-TODO human voucher); not-applicable
    does not block (it is reported); failed and needs-judgement block.

    `comparable` says the function was judged comparable beforehand (see `static_applicability`):
    a `not-applicable` result at run time (the Python would not load, the harness did not build)
    then means the comparison could not be done, which is `unverified`, never a free pass.
    """
    st = eq["status"]
    if st == "not-applicable" and comparable:
        return "unverified", f"equivalence could not be checked ({eq.get('reason')})"
    if st in ("passed", "not-applicable"):
        return "accepted", None
    if st == "passed-judged":
        if needs_review:
            if acked:
                return "accepted", None
            return "unverified", (
                "equivalence was established only by the judge and this TODO is flagged needs_review: "
                "needs a rules-level pass or --ack-review TODO_ID"
            )
        if not (accept_judged or eq.get("accept_judged")):
            return "unverified", (
                "equivalence was established only by the judge, which is not accepted by default: "
                "a human decides with --accept-judged (or accept_judged = true under [equivalence] "
                "in python2rust.toml)"
            )
        return "accepted", None
    if st == "failed":
        return "failed", f"the patched function differs from the Python: {eq.get('reason')}"
    return "unverified", f"equivalence unproven ({eq.get('reason')})"


def judged_accepted_by(
    eq: dict[str, Any], *, needs_review: bool, acked: bool, accept_judged: bool
) -> str | None:
    """Who vouched for an accepted judged pass, for the `apply` document (None: nobody had to).

    `accept-judged`: a plain function accepted because `--accept-judged` (or the TOML key) was
    given, which never lifts the needs_review rule; `ack-review`: a needs_review TODO accepted
    because its id was acknowledged. A rules-level pass, a failure or an unaccepted judged pass
    has no voucher.
    """
    decision = apply_decision(
        eq, needs_review=needs_review, acked=acked, accept_judged=accept_judged
    )[0]
    if eq["status"] != "passed-judged" or decision != "accepted":
        return None
    return "ack-review" if needs_review else "accept-judged"


def equiv_for_function(
    modules: list[CheckModule],
    index: int,
    files: list[dict[str, Any]],
    function: str,
    opts: EquivOptions,
) -> dict[str, Any]:
    """Equivalence of one function of `modules[index]` (the `apply` gate): the `equiv` apply fields.

    `modules` is the whole crate the function lives in (project mode: its import component) and
    `files` its ladder verdicts; only the one function is compared. A cached judge `same` is never
    enough here: it is asked again (`judge_reconfirm`), so a judged result in the document always
    has `cached: false`.
    """
    from python2rust.verify.ladder import Unit

    opts = replace(opts, judge_reconfirm=True)
    fl = files[index]
    doc = run_equiv([Unit(m) for m in modules], files, opts, only=function, only_file=index)
    fn = next((f for f in fl["functions"] if f["function"] == function), None)
    if fn is None or "equiv" not in fn:
        return {
            "status": "not-applicable",
            "reason": "function not found",
            "inputs": 0,
            "counterexample": None,
            "drift": [],
            "judged": [],
        }
    return {
        "accept_judged": opts.judged_accepted,
        "status": fn["equiv"],
        "reason": fn["equiv_reason"],
        "inputs": fn["equiv_inputs"],
        "counterexample": fn["equiv_counterexample"],
        "drift": fn["equiv_drift"],
        "judged": [j for j in doc["judged"] if j["function"] == function],
    }
