"""Postgres access: one small connection pool per process (serverless-friendly)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import resources
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from opsagent.config import get_settings

_pool: ConnectionPool | None = None

# Supabase's transaction pooler (port 6543) does not support prepared statements,
# so they are disabled everywhere for one consistent behaviour.
CONN_KWARGS = {"autocommit": True, "prepare_threshold": None, "row_factory": dict_row}


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            get_settings().database_url,
            min_size=1,
            max_size=5,
            kwargs=CONN_KWARGS,
            open=True,
        )
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


@contextmanager
def conn() -> Iterator[Connection]:
    with pool().connection() as c:
        yield c


@contextmanager
def tx() -> Iterator[Connection]:
    """A connection inside an explicit transaction."""
    with pool().connection() as c, c.transaction():
        yield c


def fetchone(sql: str, params: Any = None) -> dict | None:
    with conn() as c:
        return c.execute(sql, params).fetchone()


def fetchall(sql: str, params: Any = None) -> list[dict]:
    with conn() as c:
        return c.execute(sql, params).fetchall()


def execute(sql: str, params: Any = None) -> int:
    with conn() as c:
        return c.execute(sql, params).rowcount


def jsonb(value: Any) -> Jsonb:
    return Jsonb(json.loads(json.dumps(value, default=str)))


def migrate(url: str | None = None) -> list[str]:
    """Apply SQL migrations in order, then the LangGraph checkpointer schema."""
    from langgraph.checkpoint.postgres import PostgresSaver

    s = get_settings()
    target = url or s.database_url_direct or s.database_url
    applied: list[str] = []
    with Connection.connect(target, **CONN_KWARGS) as c:
        c.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
        )
        done = {r["version"] for r in c.execute("SELECT version FROM schema_migrations").fetchall()}
        files = sorted(
            (f for f in resources.files("opsagent.db.migrations").iterdir() if f.name.endswith(".sql")),
            key=lambda f: f.name,
        )
        for f in files:
            if f.name in done:
                continue
            with c.transaction():
                c.execute(f.read_text())
                c.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (f.name,))
            applied.append(f.name)
        PostgresSaver(c).setup()
    return applied
