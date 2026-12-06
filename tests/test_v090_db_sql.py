"""Tests for v0.9.0 Database & SQL Pack: duckdb, sqlite3, asyncpg, psycopg/psycopg2, sqlalchemy, sqlmodel."""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from python2rust.cli.main import main
from python2rust.core import translate_source
from python2rust.verify import sandbox
from python2rust.verify.check import VETTED_CRATES


@pytest.fixture(autouse=True)
def _reset_cli_sandbox():
    sandbox.reset_cli()
    yield
    sandbox.reset_cli()


def test_duckdb_connect_and_execute() -> None:
    code = textwrap.dedent(
        """
        import duckdb

        def setup_analytics(path: str) -> None:
            mem = duckdb.connect()
            mem.execute("CREATE TABLE events (id INTEGER, name VARCHAR)")
            mem.commit()
            mem.close()

            disk = duckdb.connect(path)
            disk.execute("CREATE TABLE metrics (k VARCHAR, v DOUBLE)")
            disk.close()
        """
    ).lstrip()
    r = translate_source(code, "analytics.py")
    assert not r.todos, r.todos
    assert "duckdb::Connection::open_in_memory()" in r.rust
    assert "duckdb::Connection::open(" in r.rust
    assert "execute_batch(" in r.rust
    assert "duckdb" in r.required_crates
    assert r.required_crates["duckdb"]["features"] == ["bundled"]


def test_sqlite3_connect_execute_and_script() -> None:
    code = textwrap.dedent(
        """
        import sqlite3

        def init_local_db(path: str) -> int:
            mem = sqlite3.connect(":memory:")
            mem.executescript("CREATE TABLE kv (k TEXT, v TEXT);")
            rows = mem.execute("INSERT INTO kv VALUES ('a', 'b')")
            mem.commit()
            mem.close()

            disk = sqlite3.connect(path)
            disk.close()
            return rows
        """
    ).lstrip()
    r = translate_source(code, "local_db.py")
    assert not r.todos, r.todos
    assert "rusqlite::Connection::open_in_memory()" in r.rust
    assert "rusqlite::Connection::open(" in r.rust
    assert "rusqlite" in r.required_crates
    assert r.required_crates["rusqlite"]["features"] == ["bundled"]


def test_asyncpg_and_psycopg_translate_cleanly() -> None:
    code = textwrap.dedent(
        """
        import asyncpg
        import psycopg

        async def run_pg_async(dsn: str) -> int:
            pool = await asyncpg.create_pool(dsn)
            n = await pool.execute("DELETE FROM sessions WHERE expired = true")
            await pool.close()
            conn = await asyncpg.connect(dsn)
            m = await conn.execute("ANALYZE")
            await conn.close()
            return n + m

        def run_pg_sync(dsn: str) -> int:
            client = psycopg.connect(dsn)
            n = client.execute("VACUUM")
            client.commit()
            client.close()
            return n
        """
    ).lstrip()
    r = translate_source(code, "pg_jobs.py")
    assert not r.todos, r.todos
    assert "sqlx::PgPool::connect(" in r.rust
    assert "<sqlx::PgConnection as sqlx::Connection>::connect(" in r.rust
    assert "postgres::Client::connect(" in r.rust
    assert "sqlx" in r.required_crates
    assert "postgres" in r.required_crates


def test_sqlalchemy_orm2_and_sqlmodel_translate_to_fromrow_structs() -> None:
    code = textwrap.dedent(
        """
        from datetime import datetime
        from uuid import UUID
        from sqlalchemy import create_engine, text
        from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
        from sqlmodel import Field, SQLModel

        class Base(DeclarativeBase):
            pass

        class User(Base):
            __tablename__ = "users"

            id: Mapped[int] = mapped_column(primary_key=True)
            email: Mapped[str]
            bio: Mapped[str | None] = mapped_column(default=None)
            created_at: Mapped[datetime]

        class Hero(SQLModel, table=True):
            id: UUID
            name: str
            power: int = Field(default=10)

        def make_query(table_name: str) -> str:
            return text(f"SELECT * FROM {table_name}")

        def open_engine(url: str) -> None:
            pool = create_engine(url)
            _ = pool
        """
    ).lstrip()
    r = translate_source(code, "orm_models.py")
    assert not r.todos, r.todos
    assert "pub struct User" in r.rust
    assert "pub struct Hero" in r.rust
    assert "sqlx::FromRow" in r.rust
    assert "SQL table: `users`" in r.rust
    assert "pub struct Base" not in r.rust
    assert "sqlx::PgPool::connect_lazy(" in r.rust
    assert "sqlx" in r.required_crates


def test_db_crates_are_vetted() -> None:
    for crate in ("duckdb", "rusqlite", "sqlx", "postgres", "sea-orm", "deadpool-postgres"):
        assert crate in VETTED_CRATES


def test_sqlite_postgres_sqlalchemy_and_sqlmodel_pass_clippy(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = textwrap.dedent(
        """
        from datetime import datetime
        from uuid import UUID
        import sqlite3
        import asyncpg
        import psycopg
        from sqlalchemy import create_engine, text
        from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
        from sqlmodel import Field, SQLModel

        class Base(DeclarativeBase):
            pass

        class User(Base):
            __tablename__ = "users"
            id: Mapped[int] = mapped_column(primary_key=True)
            email: Mapped[str]
            bio: Mapped[str | None] = mapped_column(default=None)
            created_at: Mapped[datetime]

        class Hero(SQLModel, table=True):
            id: UUID
            name: str
            power: int = Field(default=10)

        def init_sqlite(path: str) -> int:
            mem = sqlite3.connect(":memory:")
            mem.executescript("CREATE TABLE kv (k TEXT, v TEXT);")
            rows = mem.execute("INSERT INTO kv VALUES ('a', 'b')")
            mem.commit()
            mem.close()
            disk = sqlite3.connect(path)
            disk.close()
            return rows

        async def run_pg_async(dsn: str) -> int:
            pool = await asyncpg.create_pool(dsn)
            n = await pool.execute(text("DELETE FROM sessions WHERE expired = true"))
            await pool.close()
            conn = await asyncpg.connect(dsn)
            m = await conn.execute("ANALYZE")
            await conn.close()
            return n + m

        def run_pg_sync(dsn: str) -> int:
            client = psycopg.connect(dsn)
            n = client.execute("VACUUM")
            client.commit()
            client.close()
            pool = create_engine(dsn)
            _ = pool
            return n
        """
    ).lstrip()
    src = tmp_path / "db_pack.py"
    src.write_text(code, encoding="utf-8")
    rc = main(["verify", str(src), "--level", "clippy", "--json"])
    out = capsys.readouterr().out
    data = json.loads(out[: out.rfind("}") + 1])
    assert rc == 0, json.dumps(data, indent=2)
