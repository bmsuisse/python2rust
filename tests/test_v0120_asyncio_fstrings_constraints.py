"""Tests for v0.12.0: asyncio concurrency primitives (tokio), f-string display/repr/g-spec, Field constant bounds & allow_inf_nan."""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from python2rust.cli.main import main
from python2rust.core import Config, translate_project, translate_source
from python2rust.verify import sandbox


@pytest.fixture(autouse=True)
def _reset_cli_sandbox():
    sandbox.reset_cli()
    yield
    sandbox.reset_cli()


def test_asyncio_gather_wait_for_create_task_and_sync_primitives() -> None:
    code = textwrap.dedent(
        """
        import asyncio

        async def fetch_a(x: int) -> int:
            await asyncio.sleep(0.01)
            return x + 1

        async def fetch_b(name: str) -> str:
            await asyncio.sleep(0.01)
            return name.upper()

        async def orchestrate(x: int, name: str) -> tuple[int, str]:
            a, b = await asyncio.gather(fetch_a(x), fetch_b(name))
            c = await asyncio.wait_for(fetch_a(a), timeout=2.5)
            task: asyncio.Task[int] = asyncio.create_task(fetch_a(c))
            if not task.done():
                _ = task.cancel()
            lock = asyncio.Lock()
            sem = asyncio.Semaphore(4)
            ev = asyncio.Event()
            async with lock:
                async with sem:
                    ev.set()
            return c, b
        """
    ).lstrip()
    r = translate_source(code, "async_ops.py")
    assert not r.todos, r.todos
    assert "tokio::join!" in r.rust
    assert "tokio::time::timeout(" in r.rust
    assert "tokio::spawn(" in r.rust
    assert "tokio::sync::Mutex::new(())" in r.rust
    assert "tokio::sync::Semaphore::new(" in r.rust
    assert "tokio::sync::Notify::new()" in r.rust
    assert "tokio" in r.required_crates
    feats = set(r.required_crates["tokio"]["features"])
    assert {"rt", "time", "sync", "macros"} <= feats


def test_asyncio_gather_starred_and_to_thread() -> None:
    code = textwrap.dedent(
        """
        import asyncio

        def heavy_double(n: int) -> int:
            return n * 2

        async def run_batch(xs: list[int]) -> list[int]:
            tasks = [asyncio.create_task(asyncio.to_thread(heavy_double, x)) for x in xs]
            return await asyncio.gather(*tasks)
        """
    ).lstrip()
    r = translate_source(code, "batch.py")
    assert not r.todos, r.todos
    assert "tokio::task::spawn_blocking(" in r.rust
    assert "tokio::spawn(" in r.rust


def test_fstrings_value_option_containers_repr_and_g_spec() -> None:
    code = textwrap.dedent(
        """
        from typing import Any, LiteralString

        def format_report(
            val: Any,
            opt_name: str | None,
            opt_val: Any | None,
            opt_num: int | None,
            tags: list[str],
            ratio: float,
            prefix: LiteralString,
        ) -> str:
            return f"{prefix}:{val}|{opt_name}|{opt_val}|{opt_num}|{tags!r}|{val!r}|{ratio:.3g}"
        """
    ).lstrip()
    r = translate_source(code, "fmt.py")
    assert not r.todos, r.todos
    assert "serde_json::Value::String" in r.rust
    assert '"None".to_string()' in r.rust


def test_pydantic_field_const_bounds_allow_inf_nan_and_strict_str(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "pkg" / "limits.py").write_text(
        "MAX_DESC = 500\nMIN_SCORE = 0.0\n", encoding="utf-8"
    )
    (tmp_path / "pkg" / "models.py").write_text(
        textwrap.dedent(
            """
            from pydantic import BaseModel, Field
            from pkg.limits import MAX_DESC, MIN_SCORE

            class Item(BaseModel):
                title: str = Field(min_length=1, max_length=MAX_DESC, strict=True)
                note: str | None = Field(default=None, max_length=MAX_DESC)
                score: float = Field(ge=MIN_SCORE, allow_inf_nan=False)
            """
        ).lstrip(),
        encoding="utf-8",
    )
    res = translate_project(tmp_path, config=Config(profile="fastapi", format=False))
    m_res = res.files["pkg/models.py"]
    assert not m_res.todos, m_res.todos
    assert "Rule::MaxLength(500)" in m_res.rust
    assert "Rule::Ge(0.0)" in m_res.rust


def test_v0120_features_pass_cargo_clippy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = textwrap.dedent(
        """
        import asyncio
        from typing import Any, LiteralString
        from pydantic import BaseModel, Field

        MAX_NAME = 120

        class JobSpec(BaseModel):
            name: str = Field(min_length=1, max_length=MAX_NAME, strict=True)
            weight: float = Field(ge=0.0, allow_inf_nan=False)

        def double_sync(x: int) -> int:
            return x * 2

        async def worker(x: int) -> int:
            await asyncio.sleep(0.01)
            return x + 1

        async def run_pipeline(
            x: int, payload: Any, label: str | None, tag: LiteralString
        ) -> str:
            a, b = await asyncio.gather(worker(x), worker(x + 1))
            timed = await asyncio.wait_for(worker(a + b), timeout=5.0)
            threaded = await asyncio.to_thread(double_sync, timed)
            lock = asyncio.Lock()
            sem = asyncio.Semaphore(2)
            ev = asyncio.Event()
            async with lock:
                async with sem:
                    ev.set()
            return f"{tag}:{threaded}:{payload}:{label}"
        """
    ).lstrip()
    src = tmp_path / "v0120_clippy.py"
    src.write_text(code, encoding="utf-8")
    rc = main(["verify", str(src), "--level", "clippy", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert out["files"][0]["rungs"]["check"]["status"] == "pass", json.dumps(out, indent=2)
    assert out["files"][0]["rungs"]["clippy"]["status"] == "pass", json.dumps(out, indent=2)
    assert out["summary"]["todo_count"] == 0
    assert rc in (0, 1)
