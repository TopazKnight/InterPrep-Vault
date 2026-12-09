"""Database connection pooling and PostgreSQL RLS transaction helpers."""

from __future__ import annotations

import math
import os
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from uuid import UUID

from psycopg import AsyncCursor
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

EMBEDDING_DIM = 768

_pool: AsyncConnectionPool | None = None


def format_vector(values: Sequence[float]) -> str:
    """Validate and serialize a 768-dim embedding vector for pgvector %s::vector."""
    if len(values) != EMBEDDING_DIM:
        raise ValueError(f"Expected {EMBEDDING_DIM} embedding dimensions, got {len(values)}")
    formatted: list[str] = []
    for value in values:
        num = float(value)
        if not math.isfinite(num):
            raise ValueError("Embedding contains non-finite float values")
        formatted.append(f"{num:.8f}")
    return "[" + ",".join(formatted) + "]"


async def init_db_pool() -> None:
    """Initialize and open the async psycopg connection pool."""
    global _pool
    if _pool is not None:
        return

    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError("DATABASE_URL environment variable is required")

    # prepare_threshold=None prevents prepared-statement collisions on Neon PgBouncer pools.
    pool = AsyncConnectionPool(
        conninfo=database_url,
        min_size=1,
        max_size=10,
        max_idle=300,
        reconnect_timeout=10,
        open=False,
        check=AsyncConnectionPool.check_connection,
        kwargs={
            "row_factory": dict_row,
            "autocommit": False,
            "prepare_threshold": None,
            "connect_timeout": 10,
        },
    )
    await pool.open(wait=True)
    try:
        async with pool.connection() as conn:
            async with conn.transaction():
                async with conn.cursor() as cur:
                    await cur.execute(
                        "SELECT rolsuper, rolbypassrls "
                        "FROM pg_roles WHERE rolname = current_user;"
                    )
                    role = await cur.fetchone()
        if not role or role["rolsuper"] or role["rolbypassrls"]:
            raise RuntimeError(
                "DATABASE_URL role can bypass Row Level Security; "
                "connect as a restricted NOBYPASSRLS role (e.g. app_user)"
            )
    except Exception:
        await pool.close()
        raise
    _pool = pool


async def close_db_pool() -> None:
    """Close the global database pool on shutdown."""
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def _get_pool() -> AsyncConnectionPool:
    if _pool is None:
        raise RuntimeError("Database pool has not been initialized")
    return _pool


@asynccontextmanager
async def db_cursor() -> AsyncIterator[AsyncCursor[DictRow]]:
    """Yield a transactional dict cursor for non-RLS queries (users auth & health)."""
    pool = _get_pool()
    async with pool.connection() as conn:
        async with conn.transaction():
            async with conn.cursor() as cur:
                yield cur


@asynccontextmanager
async def rls_cursor(user_id: UUID | str) -> AsyncIterator[AsyncCursor[DictRow]]:
    """Yield a transactional cursor scoped to the user's PostgreSQL RLS session."""
    normalized_uid = str(UUID(str(user_id)))
    pool = _get_pool()
    async with pool.connection() as conn:
        async with conn.transaction():
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT set_config('app.current_user_id', %s, true);",
                    (normalized_uid,),
                )
                yield cur


async def check_db_health() -> bool:
    """Execute a lightweight database connectivity check."""
    async with db_cursor() as cur:
        await cur.execute("SELECT 1 AS ok;")
        row = await cur.fetchone()
        return bool(row and row.get("ok") == 1)
