import json

from app.db import get_pool


def _title(question: str) -> str:
    q = " ".join(question.split())
    return q if len(q) <= 60 else q[:57].rsplit(" ", 1)[0] + "..."


async def create(user_id, question: str) -> dict:
    row = await get_pool().fetchrow(
        "INSERT INTO conversations (user_id, title) VALUES ($1, $2) RETURNING id, title", user_id, _title(question)
    )
    return {"id": str(row["id"]), "title": row["title"]}


async def owned(conversation_id: str, user_id):
    return await get_pool().fetchrow(
        "SELECT id, title FROM conversations WHERE id = $1::uuid AND user_id = $2", conversation_id, user_id
    )


async def add_message(conversation_id: str, role: str, content: str, *, sources=None, unanswered=False) -> str:
    pool = get_pool()
    mid = await pool.fetchval(
        "INSERT INTO messages (conversation_id, role, content, sources, unanswered) "
        "VALUES ($1::uuid, $2, $3, $4::jsonb, $5) RETURNING id",
        conversation_id, role, content, json.dumps(sources) if sources is not None else None, unanswered,
    )
    await pool.execute("UPDATE conversations SET updated_at = now() WHERE id = $1::uuid", conversation_id)
    return str(mid)


async def history(conversation_id: str, limit: int = 6) -> list[dict]:
    rows = await get_pool().fetch(
        "SELECT role, content FROM messages WHERE conversation_id = $1::uuid ORDER BY created_at DESC, id DESC LIMIT $2",
        conversation_id, limit,
    )
    return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]


async def list_for(user_id, limit: int = 50) -> list[dict]:
    rows = await get_pool().fetch(
        "SELECT id, title, updated_at FROM conversations WHERE user_id = $1 ORDER BY updated_at DESC LIMIT $2",
        user_id, limit,
    )
    return [{"id": str(r["id"]), "title": r["title"], "updated_at": r["updated_at"].isoformat()} for r in rows]


async def messages(conversation_id: str, user_id) -> list[dict]:
    rows = await get_pool().fetch(
        """
        SELECT m.id, m.role, m.content, m.sources, m.unanswered, f.kind AS feedback
        FROM messages m LEFT JOIN feedback f ON f.message_id = m.id AND f.user_id = $2
        WHERE m.conversation_id = $1::uuid ORDER BY m.created_at, m.id
        """,
        conversation_id, user_id,
    )
    return [
        {
            "id": str(r["id"]), "role": r["role"], "content": r["content"],
            "sources": json.loads(r["sources"]) if r["sources"] else [],
            "unanswered": r["unanswered"], "feedback": r["feedback"],
        }
        for r in rows
    ]


async def delete(conversation_id: str, user_id) -> bool:
    return bool(await get_pool().fetchval(
        "DELETE FROM conversations WHERE id = $1::uuid AND user_id = $2 RETURNING 1", conversation_id, user_id
    ))


async def log_unanswered(question: str, user_id) -> None:
    await get_pool().execute(
        "INSERT INTO unanswered_questions (question, user_id) VALUES ($1, $2)", question[:1000], user_id
    )


async def set_feedback(message_id: str, user_id, kind: str, note: str | None) -> bool:
    """Only the owner of the conversation can rate its messages."""
    ok = await get_pool().fetchval(
        "SELECT 1 FROM messages m JOIN conversations c ON c.id = m.conversation_id "
        "WHERE m.id = $1::uuid AND c.user_id = $2 AND m.role = 'assistant'",
        message_id, user_id,
    )
    if not ok:
        return False
    await get_pool().execute(
        """
        INSERT INTO feedback (message_id, user_id, kind, note) VALUES ($1::uuid, $2, $3, $4)
        ON CONFLICT (message_id, user_id) DO UPDATE SET kind = EXCLUDED.kind, note = EXCLUDED.note
        """,
        message_id, user_id, kind, (note or "")[:500] or None,
    )
    return True
