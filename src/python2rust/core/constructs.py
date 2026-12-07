"""CONSTRUCTS: what python2rust translates, generated from the lowering tables themselves.

Each row is `{id, name, status, phase, codes}`; status is `supported`, `partial` (a subset of the
construct) or `todo` (always an explicit TODO with the listed stable codes). Because the rows come
from the handler methods (`expr_*`, `st_*`, `b_*`, `m_*`) and `STMT_CODES`, they cannot drift from
what the translator really does.
"""

from __future__ import annotations

from typing import TypedDict

from .config import DEFAULT_LIBRARY_MAP
from .lower.stmts import STMT_CODES, StmtLowerer


class Construct(TypedDict):
    id: str
    name: str
    status: str
    phase: str
    codes: list[str]


# Handlers that exist but only cover a subset of the construct, with the codes their TODOs use.
PARTIAL = {
    "expr.Call": ["PY2RS019", "PY2RS034"],
    "expr.Subscript": ["PY2RS019", "PY2RS023", "PY2RS038"],
    "expr.Compare": ["PY2RS038"],
    "expr.BoolOp": ["PY2RS036"],
    "expr.JoinedStr": ["PY2RS022"],
    "expr.Attribute": ["PY2RS029"],
    "expr.Lambda": ["PY2RS015"],
    "expr.NamedExpr": ["PY2RS021"],
    "expr.Name": ["PY2RS004"],
    "stmt.Match": ["PY2RS020"],
    "stmt.While": ["PY2RS003", "PY2RS021"],
    "stmt.For": ["PY2RS003", "PY2RS039"],
    "stmt.Assign": ["PY2RS003", "PY2RS040"],
    "stmt.AugAssign": ["PY2RS038"],
    "stmt.Delete": ["PY2RS003"],
    "stmt.Import": ["PY2RS010"],
    "stmt.ImportFrom": ["PY2RS010"],
    # 0.2: lowered, with documented gaps
    "expr.Await": ["PY2RS011"],
    "stmt.Raise": ["PY2RS024"],
    "stmt.Try": ["PY2RS012", "PY2RS024"],
    "stmt.With": ["PY2RS025"],
    "stmt.AsyncWith": ["PY2RS025"],
}
PHASE_02 = frozenset({"expr.Await", "stmt.Raise", "stmt.Try", "stmt.With", "stmt.AsyncWith"})
TODO_EXPRS = {
    "Yield": "PY2RS027",
    "YieldFrom": "PY2RS027",
}
OTHER: list[Construct] = [
    {"id": "model.BaseModel", "name": "Pydantic BaseModel", "status": "supported", "phase": "0.1", "codes": ["PY2RS017", "PY2RS043", "PY2RS049"]},
    {"id": "model.dataclass", "name": "dataclass", "status": "supported", "phase": "0.1", "codes": []},
    {"id": "model.TypedDict", "name": "TypedDict", "status": "supported", "phase": "0.1", "codes": []},
    {"id": "model.NamedTuple", "name": "NamedTuple", "status": "supported", "phase": "0.1", "codes": []},
    {"id": "model.NewType", "name": "NewType", "status": "supported", "phase": "0.1", "codes": []},
    {"id": "model.Enum", "name": "Enum / StrEnum / IntEnum", "status": "supported", "phase": "0.1", "codes": ["PY2RS037"]},
    {"id": "type.Literal", "name": "Literal (string) -> enum", "status": "supported", "phase": "0.1", "codes": ["PY2RS009"]},
    {"id": "type.Union", "name": "Union / X | Y -> untagged enum", "status": "supported", "phase": "0.1", "codes": ["PY2RS008", "PY2RS009"]},
    {"id": "type.alias", "name": "type alias / PEP 695 type", "status": "supported", "phase": "0.1", "codes": []},
    {"id": "module.constant", "name": "module-level constant", "status": "partial", "phase": "0.1", "codes": ["PY2RS032"]},
    {"id": "module.import", "name": "import (typing/pydantic/mapped/library)", "status": "partial", "phase": "0.1", "codes": ["PY2RS010"]},
    {"id": "model.validator", "name": "validators and computed fields", "status": "todo", "phase": "0.2", "codes": ["PY2RS018"]},
    {"id": "class.plain", "name": "plain class / methods / inheritance", "status": "partial", "phase": "0.2", "codes": ["PY2RS013"]},
    {"id": "class.trait", "name": "Protocol / ABC -> Rust trait", "status": "partial", "phase": "0.2", "codes": ["PY2RS013"]},
    {"id": "func.async", "name": "async def / await of coroutines", "status": "partial", "phase": "0.2", "codes": ["PY2RS011"]},
    {"id": "async.sleep", "name": "asyncio.sleep", "status": "supported", "phase": "0.2", "codes": []},
    {"id": "async.gather", "name": "asyncio.gather", "status": "partial", "phase": "0.2", "codes": ["PY2RS019"]},
    {"id": "async.create_task", "name": "asyncio.create_task", "status": "partial", "phase": "0.2", "codes": ["PY2RS019"]},
    {"id": "async.sync_primitives", "name": "asyncio.Lock / Semaphore / Event", "status": "partial", "phase": "0.2", "codes": ["PY2RS019"]},
    {"id": "async.timeout", "name": "asyncio.wait_for / timeout", "status": "partial", "phase": "0.2", "codes": ["PY2RS019"]},
    {"id": "exception.class", "name": "exception classes (kind tree)", "status": "partial", "phase": "0.2", "codes": ["PY2RS013"]},
    {"id": "project.mode", "name": "multi-module projects", "status": "partial", "phase": "0.2", "codes": ["PY2RS054", "PY2RS055"]},
    {"id": "test.pytest", "name": "pytest / unittest / doctest -> #[test]", "status": "partial", "phase": "0.2", "codes": ["PY2RS052", "PY2RS053"]},
    {"id": "func.generator", "name": "generator function", "status": "todo", "phase": "0.2", "codes": ["PY2RS027"]},
    {"id": "func.decorator", "name": "decorators", "status": "todo", "phase": "0.2", "codes": ["PY2RS014"]},
    {"id": "func.variadic", "name": "*args / **kwargs parameters", "status": "partial", "phase": "0.1", "codes": ["PY2RS015", "PY2RS034"]},
    {"id": "func.defaults", "name": "default arguments", "status": "partial", "phase": "0.1", "codes": ["PY2RS016", "PY2RS033"]},
    {"id": "fastapi.router", "name": "FastAPI / APIRouter route decorators -> #[utoipa::path]", "status": "partial", "phase": "0.2", "codes": ["PY2RS064", "PY2RS065"]},
    {"id": "fastapi.http_exception", "name": "FastAPI raise HTTPException -> PyError::http / ApiError", "status": "supported", "phase": "0.2", "codes": []},
    {"id": "fastapi.depends", "name": "FastAPI Depends() -> extractor/middleware TODO (auth-before-422)", "status": "todo", "phase": "0.2", "codes": ["PY2RS064"]},
]  # fmt: skip


def build_constructs() -> list[Construct]:
    rows: list[Construct] = []

    def add(cid: str, name: str, status: str, phase: str, codes: list[str]) -> None:
        rows.append({"id": cid, "name": name, "status": status, "phase": phase, "codes": codes})

    for attr in sorted(_inherited(StmtLowerer)):
        kind, _, rest = attr.partition("_")
        if kind == "expr" and rest and rest not in TODO_EXPRS:
            cid = f"expr.{rest}"
            codes = PARTIAL.get(cid)
            phase = "0.2" if cid in PHASE_02 else "0.1"
            add(cid, f"{rest} expression", "partial" if codes else "supported", phase, codes or [])
        elif kind == "b" and rest:
            add(f"builtin.{rest}", f"{rest}()", "supported", "0.1", ["PY2RS019"])
        elif kind == "m" and rest.count("_") >= 1:
            owner, _, method = rest.partition("_")
            add(f"method.{owner}.{method}", f"{owner}.{method}()", "supported", "0.1", ["PY2RS019"])
    for name, code in TODO_EXPRS.items():
        add(f"expr.{name}", f"{name} expression", "todo", "0.2", [code])
    for attr in sorted(a for a in dir(StmtLowerer) if a.startswith("st_")):
        cid = f"stmt.{attr[3:]}"
        codes = PARTIAL.get(cid)
        phase = "0.2" if cid in PHASE_02 else "0.1"
        add(cid, f"{attr[3:]} statement", "partial" if codes else "supported", phase, codes or [])
    for stmt, (code, what) in sorted(STMT_CODES.items()):
        add(f"stmt.{stmt}", what, "todo", "0.2", [code])
    rows.extend(OTHER)
    for module in sorted({name.split(".")[0] for name in DEFAULT_LIBRARY_MAP}):
        add(
            f"library.{module}", f"{module} (mapped functions only)", "partial", "0.2", ["PY2RS019"]
        )
    return rows


def _inherited(cls: type) -> set[str]:
    return {name for base in cls.__mro__ for name in vars(base)}


CONSTRUCTS: list[Construct] = build_constructs()
