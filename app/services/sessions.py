"""Anonymous visitor sessions.

A session is a random token held by the browser. Only its SHA-256 is stored, so a database
leak does not leak usable tokens. Everything a visitor uploads is owned by that session id
and deleted when the session expires.
"""

import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from app.config import settings
from app.db import get_pool

DEMO_OWNER = "demo"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def create_session() -> tuple[str, datetime]:
    token = secrets.token_urlsafe(24)
    expires = datetime.now(timezone.utc) + timedelta(hours=settings.SESSION_TTL_HOURS)
    await get_pool().execute("INSERT INTO sessions (id, expires_at) VALUES ($1, $2)", hash_token(token), expires)
    return token, expires


async def resolve(token: str | None) -> str | None:
    """Return the owner id for a live token, else None."""
    if not token or len(token) > 100:
        return None
    return await get_pool().fetchval(
        "SELECT id FROM sessions WHERE id = $1 AND expires_at > now()", hash_token(token)
    )


async def delete_owner_data(owner: str) -> None:
    if owner == DEMO_OWNER:
        return
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            await conn.execute("DELETE FROM documents WHERE owner = $1", owner)
            await conn.execute("DELETE FROM sessions WHERE id = $1", owner)


async def purge_expired() -> int:
    """Delete documents (and, by cascade, chunks) of expired or unknown sessions, then the
    expired sessions. Returns the number of documents removed."""
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            status = await conn.execute(
                """
                DELETE FROM documents d
                WHERE d.owner <> $1
                  AND NOT EXISTS (SELECT 1 FROM sessions s WHERE s.id = d.owner AND s.expires_at > now())
                """,
                DEMO_OWNER,
            )
            await conn.execute("DELETE FROM sessions WHERE expires_at <= now()")
    return int(status.split()[-1])
