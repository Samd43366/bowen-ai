import logging
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import asyncpg

from app.config import settings

log = logging.getLogger("bowenai.db")

pool: asyncpg.Pool | None = None
SUPPORTS_ITERATIVE_SCAN = False

_SCHEMA = Path(__file__).with_name("schema.sql")
_SCHEMA_LOCK_ID = 727_001


def clean_dsn(dsn: str) -> str:
    """Drop libpq-only query parameters that asyncpg would forward to the server as
    settings (Neon connection strings include channel_binding, which would fail)."""
    parts = urlsplit(dsn)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k not in {"channel_binding"}]
    return urlunsplit(parts._replace(query=urlencode(query)))


def get_pool() -> asyncpg.Pool:
    if pool is None:
        raise RuntimeError("Database pool is not initialised")
    return pool


async def init_pool() -> None:
    global pool
    if not settings.DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not set")
    pool = await asyncpg.create_pool(
        clean_dsn(settings.DATABASE_URL),
        min_size=1,
        max_size=5,
        command_timeout=30,
        # Required when the URL points at a transaction-mode pooler (pgbouncer, Supabase).
        statement_cache_size=0,
    )


async def close_pool() -> None:
    global pool
    if pool is not None:
        await pool.close()
        pool = None


async def init_schema() -> None:
    """Create tables if needed, verify the vector dimension, detect pgvector features."""
    global SUPPORTS_ITERATIVE_SCAN
    sql = _SCHEMA.read_text().replace("{dim}", str(int(settings.EMBEDDING_DIM)))
    async with get_pool().acquire() as conn:
        # Several workers may start at once; serialise schema creation.
        await conn.execute("SELECT pg_advisory_lock($1)", _SCHEMA_LOCK_ID)
        try:
            await conn.execute(sql)
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", _SCHEMA_LOCK_ID)

        dim = await conn.fetchval(
            "SELECT atttypmod FROM pg_attribute WHERE attrelid = 'chunks'::regclass AND attname = 'embedding'"
        )
        if dim != settings.EMBEDDING_DIM:
            raise RuntimeError(
                f"chunks.embedding is vector({dim}) but EMBEDDING_DIM={settings.EMBEDDING_DIM}. "
                "Changing the embedding model or dimension requires re-embedding: drop the chunks table and re-ingest."
            )

        version = await conn.fetchval("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        try:
            major, minor = (int(x) for x in version.split(".")[:2])
            SUPPORTS_ITERATIVE_SCAN = (major, minor) >= (0, 8)
        except Exception:  # unknown version string
            SUPPORTS_ITERATIVE_SCAN = False
        log.info("pgvector %s, iterative scan: %s", version, SUPPORTS_ITERATIVE_SCAN)
