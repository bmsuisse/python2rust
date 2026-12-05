"""CONSTRUCTS must be truthful: every probe's outcome matches the status the table reports."""

from __future__ import annotations

import pytest

from python2rust.core import CONSTRUCTS, DIAGNOSTIC_CODES, translate_source

BY_ID = {c["id"]: c for c in CONSTRUCTS}

# construct id -> a snippet that exercises it
PROBES: dict[str, str] = {
    "stmt.Raise": "def f(a: int) -> int:\n    if a:\n        raise ValueError('x')\n    return a\n",
    "stmt.Try": "def f(s: str) -> int:\n    try:\n        return int(s)\n    except ValueError:\n        return 0\n",
    "stmt.With": "from contextlib import suppress\n\n\ndef f(d: dict[str, int]) -> None:\n    with suppress(KeyError):\n        del d['a']\n",
    "expr.Await": "async def g() -> int:\n    return 1\n\n\nasync def f() -> int:\n    return await g()\n",
    "func.async": "async def f(a: int) -> int:\n    return a\n",
    "async.sleep": "import asyncio\n\n\nasync def f() -> None:\n    await asyncio.sleep(0)\n",
    "async.gather": "import asyncio\n\n\nasync def g() -> int:\n    return 1\n\n\nasync def f() -> None:\n    await asyncio.gather(g(), g())\n",
    "async.create_task": "import asyncio\n\n\nasync def g() -> int:\n    return 1\n\n\nasync def f() -> None:\n    asyncio.create_task(g())\n",
    "async.sync_primitives": "import asyncio\n\n\nasync def f() -> None:\n    lock = asyncio.Lock()\n",
    "async.timeout": "import asyncio\n\n\nasync def g() -> int:\n    return 1\n\n\nasync def f() -> None:\n    await asyncio.wait_for(g(), 1)\n",
    "stmt.AsyncWith": "async def f(lock: object) -> None:\n    async with lock:\n        pass\n",
    "stmt.AsyncFor": "async def f(xs: list[int]) -> None:\n    async for x in xs:\n        pass\n",
    "stmt.TryStar": "def f() -> None:\n    try:\n        pass\n    except* ValueError:\n        pass\n",
    "stmt.Global": "def f() -> None:\n    global x\n",
    "stmt.ClassDef": "def f() -> None:\n    class A:\n        pass\n",
    "stmt.FunctionDef": "def f() -> None:\n    def g() -> None:\n        pass\n",
    "class.plain": "class A:\n    def f(self) -> int:\n        return 1\n",
    "func.generator": "def f() -> int:\n    yield 1\n",
    "func.decorator": "import functools\n\n\n@functools.cache\ndef f(a: int) -> int:\n    return a\n",
    "model.validator": "from pydantic import BaseModel, field_validator\n\n\nclass A(BaseModel):\n    x: int\n\n    @field_validator('x')\n    def v(cls, x: int) -> int:\n        return x\n",
    "exception.class": "class E(ValueError):\n    pass\n",
    "expr.ListComp": "def f(n: int) -> list[int]:\n    return [i for i in range(n)]\n",
    "expr.DictComp": "def f(n: int) -> dict[int, int]:\n    return {i: i for i in range(n)}\n",
    "stmt.Match": "def f(n: int) -> int:\n    match n:\n        case 1:\n            return 1\n        case _:\n            return 0\n",
    "library.json": "import json\n\n\ndef f(s: str) -> str:\n    return json.dumps(json.loads(s))\n",
    "library.re": "import re\n\n\ndef f(s: str) -> str:\n    return re.sub('a', 'b', s)\n",
}


def test_ids_are_unique_and_codes_registered() -> None:
    assert len(BY_ID) == len(CONSTRUCTS)
    assert all(c["status"] in ("supported", "partial", "todo") for c in CONSTRUCTS)
    assert all(c["phase"] in ("0.1", "0.2") for c in CONSTRUCTS)
    assert all(code in DIAGNOSTIC_CODES for c in CONSTRUCTS for code in c["codes"])
    assert all(set(c) == {"id", "name", "status", "phase", "codes"} for c in CONSTRUCTS)


@pytest.mark.parametrize("cid", sorted(PROBES))
def test_table_matches_behaviour(cid: str) -> None:
    result = translate_source(PROBES[cid], "probe.py")
    codes = [t.code for t in result.todos]
    if BY_ID[cid]["status"] == "todo":
        assert codes, f"{cid} is listed as todo but translates without a TODO"
    else:
        assert not codes, f"{cid} is listed as {BY_ID[cid]['status']} but yields {codes}"
