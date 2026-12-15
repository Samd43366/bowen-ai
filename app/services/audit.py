import json

from app.db import get_pool


async def record(actor, action: str, target: str | None = None, detail: dict | None = None) -> None:
    """Append to the activity log. `actor` is a users row (or None for system events)."""
    await get_pool().execute(
        "INSERT INTO audit_log (actor_id, actor_email, action, target, detail) VALUES ($1, $2, $3, $4, $5::jsonb)",
        actor["id"] if actor else None,
        actor["email"] if actor else None,
        action,
        target,
        json.dumps(detail) if detail else None,
    )
