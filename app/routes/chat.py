import json
import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, field_validator

from app import ratelimit
from app.config import settings
from app.db import get_pool
from app.deps import client_ip, csrf_guard, optional_user, require_user
from app.services import conversations, rag

log = logging.getLogger("bowenai.chat")
router = APIRouter(prefix="/api", dependencies=[Depends(csrf_guard)])
_NO_STORE = {"Cache-Control": "no-store"}


class Turn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=2000)


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=settings.MAX_QUESTION_CHARS)
    conversation_id: str | None = None
    history: list[Turn] = Field(default_factory=list, max_length=12)  # used for guests only

    @field_validator("question")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("question is empty")
        return v


class FeedbackIn(BaseModel):
    kind: Literal["helpful", "wrong"]
    note: str | None = Field(default=None, max_length=500)


def _line(event: dict) -> bytes:
    return (json.dumps(event, ensure_ascii=False) + "\n").encode()


@router.get("/config")
async def public_config():
    return JSONResponse(
        {
            "app_name": settings.APP_NAME,
            "org_name": settings.ORG_NAME,
            "disclaimer": settings.DISCLAIMER,
            "show_citations": settings.SHOW_CITATIONS,
            "example_questions": settings.example_questions,
            "max_question_chars": settings.MAX_QUESTION_CHARS,
        },
    )


@router.get("/documents")
async def public_documents():
    """Titles of the documents answers are drawn from. No content, no filenames."""
    rows = await get_pool().fetch(
        "SELECT title, category, updated_at FROM documents WHERE status = 'ready' ORDER BY category, title"
    )
    return JSONResponse(
        {"documents": [{"title": r["title"], "category": r["category"], "updated_at": r["updated_at"].isoformat()} for r in rows]},
        headers=_NO_STORE,
    )


@router.post("/ask")
async def ask(request: Request, body: AskIn, user=Depends(optional_user)):
    if user is None:
        key, spec = f"guest:{client_ip(request)}", settings.GUEST_ASK_RATE_LIMIT
    else:
        key, spec = f"user:{user['id']}", settings.ASK_RATE_LIMIT
    if not ratelimit.allow(key, spec):
        raise HTTPException(429, "You are asking too quickly. Wait a moment and try again.")

    conversation = None
    if user is not None:
        if body.conversation_id:
            try:
                conversation = await conversations.owned(body.conversation_id, user["id"])
            except Exception:  # malformed uuid
                conversation = None
            if conversation is None:
                raise HTTPException(404, "That conversation was not found.")
            history = await conversations.history(body.conversation_id)
            conversation = {"id": str(conversation["id"]), "title": conversation["title"]}
        else:
            history = []
            conversation = await conversations.create(user["id"], body.question)
        await conversations.add_message(conversation["id"], "user", body.question)
    else:
        history = [t.model_dump() for t in body.history]

    async def stream():
        if conversation:
            yield _line({"type": "conversation", **conversation})
        try:
            async for event in rag.answer_stream(body.question, history):
                if event["type"] == "done" and conversation:
                    answered = event["answered"]
                    message_id = await conversations.add_message(
                        conversation["id"], "assistant", event["text"],
                        sources=event["sources"], unanswered=not answered,
                    )
                    if not answered:
                        await conversations.log_unanswered(body.question, user["id"])
                    yield _line({"type": "done", "message_id": message_id, "answered": answered})
                elif event["type"] == "done":
                    if not event["answered"]:
                        await conversations.log_unanswered(body.question, None)
                    yield _line({"type": "done", "answered": event["answered"]})
                else:
                    yield _line(event)
        except Exception:
            log.exception("ask failed")
            yield _line({"type": "error", "message": "Something went wrong. Try again."})

    return StreamingResponse(stream(), media_type="application/x-ndjson", headers=_NO_STORE)


@router.get("/conversations")
async def list_conversations(user=Depends(require_user)):
    return JSONResponse({"conversations": await conversations.list_for(user["id"])}, headers=_NO_STORE)


@router.get("/conversations/{conversation_id}")
async def get_conversation(conversation_id: str, user=Depends(require_user)):
    try:
        conv = await conversations.owned(conversation_id, user["id"])
    except Exception:
        conv = None
    if conv is None:
        raise HTTPException(404, "That conversation was not found.")
    return JSONResponse(
        {"id": str(conv["id"]), "title": conv["title"], "messages": await conversations.messages(conversation_id, user["id"])},
        headers=_NO_STORE,
    )


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(conversation_id: str, user=Depends(require_user)):
    try:
        ok = await conversations.delete(conversation_id, user["id"])
    except Exception:
        ok = False
    if not ok:
        raise HTTPException(404, "That conversation was not found.")
    return {"status": "deleted"}


@router.post("/messages/{message_id}/feedback")
async def feedback(message_id: str, body: FeedbackIn, user=Depends(require_user)):
    try:
        ok = await conversations.set_feedback(message_id, user["id"], body.kind, body.note)
    except Exception:
        ok = False
    if not ok:
        raise HTTPException(404, "That message was not found.")
    return {"status": "saved"}


@router.get("/documents/{document_id}/file")
async def document_file(document_id: str, user=Depends(optional_user)):
    """Original file for a source card's "Open document". Only for documents an administrator
    marked downloadable (administrators can always fetch them)."""
    try:
        row = await get_pool().fetchrow(
            "SELECT d.filename, d.content_type, d.allow_download, d.status, f.data FROM documents d "
            "JOIN document_files f ON f.document_id = d.id WHERE d.id = $1::uuid",
            document_id,
        )
    except Exception:
        row = None
    is_admin = user is not None and user["role"] == "admin"
    if row is None or not (row["allow_download"] and row["status"] == "ready" or is_admin):
        raise HTTPException(404, "Document not found.")
    name = "".join(c for c in (row["filename"] or "document") if c.isalnum() or c in " ._-")[:100] or "document"
    return Response(
        bytes(row["data"]),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "private, no-store"},
    )
