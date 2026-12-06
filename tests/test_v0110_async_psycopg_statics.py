"""Tests for v0.11.0: async with / with RAII, psycopg3 cursors & Jsonb, logging kwargs, BaseSettings & LazyLock statics, Value/set/FastAPI ergonomics."""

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


def test_psycopg3_async_with_pool_tx_cursor_and_jsonb() -> None:
    code = textwrap.dedent(
        """
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row
        from psycopg.types.json import Jsonb
        from psycopg_pool import AsyncConnectionPool

        async def upsert_and_fetch(
            pool: AsyncConnectionPool, item_id: int, payload: dict[str, str]
        ) -> list[dict[str, str]]:
            out: list[dict[str, str]] = []
            async with pool.connection() as conn, conn.transaction():
                async with conn.cursor(row_factory=dict_row) as cur:
                    await cur.execute(
                        "INSERT INTO items (id, data) VALUES ($1, $2)",
                        (item_id, Jsonb(payload)),
                    )
                    await cur.execute("SELECT data FROM items WHERE id = $1", (item_id,))
                    rows = await cur.fetchall()
                    for row in rows:
                        _ = row
            return out

        async def fetch_one_helper(conn: AsyncConnection, item_id: int) -> int:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute("SELECT id FROM items WHERE id = $1", (item_id,))
                row = await cur.fetchone()
                if row is not None:
                    return int(row)
                return cur.rowcount
        """
    ).lstrip()
    r = translate_source(code, "repo.py")
    assert not r.todos, r.todos
    assert ".acquire()" in r.rust
    assert "sqlx::Connection::begin(" in r.rust
    assert ".commit()" in r.rust
    assert "cur_rows.clear();" in r.rust
    assert "cur_rows.clone()" not in r.rust
    assert "sqlx::types::Json(" in r.rust
    assert "sqlx::query_scalar::<_, serde_json::Value>(" in r.rust
    assert ".bind(" in r.rust
    assert "&mut sqlx::PgConnection" in r.rust
    assert "sqlx" in r.required_crates


def test_logging_extra_exc_info_and_stacklevel() -> None:
    code = textwrap.dedent(
        """
        import logging

        logger = logging.getLogger(__name__)

        def record_event(user_id: int, action: str) -> None:
            logger.info(
                "user action %s",
                action,
                extra={"user_id": user_id, "source": "api"},
                stacklevel=2,
            )
            logger.error("failed", exc_info=True, stack_info=False)
        """
    ).lstrip()
    r = translate_source(code, "events.py")
    assert not r.todos, r.todos
    assert "tracing::info!" in r.rust
    assert "user_id={}" in r.rust
    assert "source={}" in r.rust
    assert "tracing::error!" in r.rust


def test_base_settings_and_cross_module_singleton_export(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "pkg" / "config.py").write_text(
        textwrap.dedent(
            """
            from pydantic_settings import BaseSettings, SettingsConfigDict

            class Settings(BaseSettings):
                model_config = SettingsConfigDict(env_file=".env", extra="ignore")

                app_name: str = "demo"
                pool_size: int = 8

            settings = Settings()
            """
        ).lstrip(),
        encoding="utf-8",
    )
    (tmp_path / "pkg" / "service.py").write_text(
        textwrap.dedent(
            """
            from typing import TYPE_CHECKING
            from pkg.config import settings

            if TYPE_CHECKING:
                from nonexistent_stub import OnlyForTypes

            def banner() -> str:
                return f"{settings.app_name}:{settings.pool_size}"
            """
        ).lstrip(),
        encoding="utf-8",
    )
    res = translate_project(tmp_path, config=Config(profile="fastapi", format=False))
    cfg_res = res.files["pkg/config.py"]
    svc_res = res.files["pkg/service.py"]
    assert not cfg_res.todos, cfg_res.todos
    assert not svc_res.todos, svc_res.todos
    assert "pub struct Settings" in cfg_res.rust
    assert "pub static SETTINGS" in cfg_res.rust or "thread_local!" in cfg_res.rust
    assert "use crate::pkg::config::Settings;" in svc_res.rust
    assert "app_name" in svc_res.rust
    assert "pool_size" in svc_res.rust


def test_contextlib_abstract_async_context_manager_and_value_ops() -> None:
    code = textwrap.dedent(
        """
        from contextlib import AbstractAsyncContextManager
        from typing import Any
        from fastapi import status
        from psycopg import AsyncConnection
        from psycopg_pool import AsyncConnectionPool

        def get_conn(pool: AsyncConnectionPool) -> AbstractAsyncContextManager[AsyncConnection]:
            return pool.connection()

        async def run_query(pool: AsyncConnectionPool, data: Any) -> tuple[int, float, list[str]]:
            async with get_conn(pool) as conn, conn.cursor() as cur:
                await cur.execute("SELECT 1")
            total = 0.0
            for item in data:
                total += float(item)
            keys = data.keys()
            return status.HTTP_200_OK, total, keys
        """
    ).lstrip()
    r = translate_source(code, "service.py")
    assert not r.todos, r.todos
    assert "200" in r.rust
    assert "as_array()" in r.rust
    assert "as_f64()" in r.rust
    assert "as_object()" in r.rust


def test_set_and_dict_bitor_operators() -> None:
    code = textwrap.dedent(
        """
        def combine(
            a: set[str], b: set[str], d1: dict[str, int], d2: dict[str, int]
        ) -> tuple[set[str], set[str], dict[str, int]]:
            u = a | b
            inter = a & b
            merged = d1 | d2
            return u, inter, merged
        """
    ).lstrip()
    r = translate_source(code, "sets_dicts.py")
    assert not r.todos, r.todos
    assert ".union(" in r.rust
    assert ".intersection(" in r.rust


def test_v0110_features_pass_cargo_clippy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = textwrap.dedent(
        """
        import logging
        from typing import Any
        from fastapi import status
        from pydantic_settings import BaseSettings, SettingsConfigDict
        from psycopg import AsyncConnection
        from psycopg.rows import dict_row
        from psycopg.types.json import Jsonb
        from psycopg_pool import AsyncConnectionPool

        logger = logging.getLogger(__name__)

        class AppSettings(BaseSettings):
            model_config = SettingsConfigDict(env_file=".env", extra="ignore")
            service: str = "orders"
            debug: bool = False

        SETTINGS = AppSettings()

        async def sync_item(
            pool: AsyncConnectionPool, item_id: int, meta: dict[str, str]
        ) -> int:
            logger.info(
                "syncing item %d",
                item_id,
                extra={"service": SETTINGS.service},
                stacklevel=1,
            )
            async with pool.connection() as conn, conn.transaction():
                async with conn.cursor(row_factory=dict_row) as cur:
                    await cur.execute(
                        "INSERT INTO items (id, meta) VALUES ($1, $2)",
                        (item_id, Jsonb(meta)),
                    )
            return status.HTTP_201_CREATED

        async def count_rows(conn: AsyncConnection, payload: Any) -> tuple[int, float]:
            async with conn.cursor(row_factory=dict_row) as cur:
                await cur.execute("SELECT id FROM items")
                rows = await cur.fetchall()
            total = 0.0
            for item in payload:
                total += float(item)
            return len(rows), total
        """
    ).lstrip()
    src = tmp_path / "v0110_clippy.py"
    src.write_text(code, encoding="utf-8")
    rc = main(["verify", str(src), "--level", "clippy", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0, json.dumps(out, indent=2)
    assert out["ok"] is True
    assert out["summary"]["todo_count"] == 0
