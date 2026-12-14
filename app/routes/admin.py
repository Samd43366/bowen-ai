"""Administrator API: documents, users, unanswered questions, feedback, activity log."""

import logging
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.config import settings
from app.db import get_pool
from app.deps import csrf_guard, require_admin
from app.services import audit, ingest
from app.services.parsing import ALLOWED_EXTENSIONS, sanitize_filename

log = logging.getLogger("bowenai.admin")
router = APIRouter(prefix="/api/admin", dependencies=[Depends(csrf_guard), Depends(require_admin)])
_NO_STORE = {"Cache-Control": "no-store"}


def _ok(data, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers=_NO_STORE)


def _doc(r) -> dict:
    return {
        "id": str(r["id"]), "title": r["title"], "category": r["category"], "filename": r["filename"],
        "size_bytes": r["size_bytes"], "status": r["status"], "error": r["error"], "n_chunks": r["n_chunks"],
        "allow_download": r["allow_download"], "updated_at": r["updated_at"].isoformat(),
    }


_DOC_COLS = "id, title, category, filename, size_bytes, status, error, n_chunks, allow_download, updated_at"


async def _read_upload(file: UploadFile) -> tuple[str, str, bytes]:
    filename = sanitize_filename(file.filename)
    if Path(filename).suffix.lower() not in ALLOWED_EXTENSIONS:
        raise HTTPException(415, "Unsupported file type. Upload a PDF, Word (.docx), .txt or .md file.")
    data = await file.read(settings.MAX_UPLOAD_BYTES + 1)
    if len(data) > settings.MAX_UPLOAD_BYTES:
        raise HTTPException(413, "File is too large.")
    if not data:
        raise HTTPException(422, "The file is empty.")
    return filename, file.content_type or "application/octet-stream", data


# ---------- overview ----------

@router.get("/overview")
async def overview():
    pool = get_pool()
    docs = {r["status"]: r["n"] for r in await pool.fetch("SELECT status, count(*) AS n FROM documents GROUP BY status")}
    row = await pool.fetchrow(
        """
        SELECT
          (SELECT count(*) FROM users) AS users,
          (SELECT count(*) FROM messages WHERE role = 'user' AND created_at > now() - interval '7 days') AS questions_7d,
          (SELECT count(*) FROM unanswered_questions WHERE status = 'open') AS open_unanswered,
          (SELECT count(*) FROM feedback WHERE kind = 'helpful') AS helpful,
          (SELECT count(*) FROM feedback WHERE kind = 'wrong') AS wrong
        """
    )
    return _ok({
        "documents": {"ready": docs.get("ready", 0), "processing": docs.get("processing", 0), "failed": docs.get("failed", 0)},
        **{k: row[k] for k in row.keys()},
    })


# ---------- documents ----------

@router.get("/documents")
async def list_documents():
    rows = await get_pool().fetch(f"SELECT {_DOC_COLS} FROM documents ORDER BY updated_at DESC")
    return _ok({"documents": [_doc(r) for r in rows]})


@router.post("/documents")
async def upload_document(
    background: BackgroundTasks,
    file: UploadFile = File(...),
    title: str = Form(default="", max_length=160),
    category: str = Form(default="General", max_length=60),
    allow_download: bool = Form(default=False),
    admin=Depends(require_admin),
):
    filename, content_type, data = await _read_upload(file)
    title = " ".join(title.split()) or Path(filename).stem[:160]
    doc_id = await ingest.create_document(
        title=title, category=" ".join(category.split()) or "General", filename=filename,
        content_type=content_type, data=data, allow_download=allow_download, uploaded_by=admin["id"],
    )
    await audit.record(admin, "document.upload", title, {"id": doc_id, "filename": filename})
    background.add_task(ingest.process_document, doc_id)
    row = await get_pool().fetchrow(f"SELECT {_DOC_COLS} FROM documents WHERE id = $1::uuid", doc_id)
    return _ok({"document": _doc(row)}, 202)


@router.put("/documents/{document_id}")
async def replace_document(document_id: str, background: BackgroundTasks, file: UploadFile = File(...),
                           admin=Depends(require_admin)):
    filename, content_type, data = await _read_upload(file)
    try:
        ok = await ingest.replace_file(document_id, filename=filename, content_type=content_type, data=data)
    except Exception:
        ok = False
    if not ok:
        raise HTTPException(404, "Document not found.")
    await audit.record(admin, "document.replace", document_id, {"filename": filename})
    background.add_task(ingest.process_document, document_id)
    row = await get_pool().fetchrow(f"SELECT {_DOC_COLS} FROM documents WHERE id = $1::uuid", document_id)
    return _ok({"document": _doc(row)}, 202)


class DocumentPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=160)
    category: str | None = Field(default=None, min_length=1, max_length=60)
    allow_download: bool | None = None


@router.patch("/documents/{document_id}")
async def edit_document(document_id: str, body: DocumentPatch, admin=Depends(require_admin)):
    try:
        row = await get_pool().fetchrow(
            f"""
            UPDATE documents SET title = COALESCE($2, title), category = COALESCE($3, category),
                allow_download = COALESCE($4, allow_download), updated_at = now()
            WHERE id = $1::uuid RETURNING {_DOC_COLS}
            """,
            document_id, body.title and " ".join(body.title.split()), body.category and " ".join(body.category.split()),
            body.allow_download,
        )
    except Exception:
        row = None
    if row is None:
        raise HTTPException(404, "Document not found.")
    await audit.record(admin, "document.edit", row["title"], body.model_dump(exclude_none=True))
    return _ok({"document": _doc(row)})


@router.delete("/documents/{document_id}")
async def delete_document(document_id: str, admin=Depends(require_admin)):
    try:
        title = await get_pool().fetchval("DELETE FROM documents WHERE id = $1::uuid RETURNING title", document_id)
    except Exception:
        title = None
    if title is None:
        raise HTTPException(404, "Document not found.")
    await audit.record(admin, "document.delete", title)
    return _ok({"status": "deleted"})


# ---------- users ----------

@router.get("/users")
async def list_users():
    rows = await get_pool().fetch(
        "SELECT id, email, name, role, level, department, email_verified, disabled, created_at, last_login_at "
        "FROM users ORDER BY created_at DESC LIMIT 500"
    )
    return _ok({"users": [
        {**{k: r[k] for k in ("email", "name", "role", "level", "department", "email_verified", "disabled")},
         "id": str(r["id"]), "created_at": r["created_at"].isoformat(),
         "last_login_at": r["last_login_at"].isoformat() if r["last_login_at"] else None}
        for r in rows
    ]})


class UserPatch(BaseModel):
    role: Literal["student", "staff", "admin"] | None = None
    disabled: bool | None = None


@router.patch("/users/{user_id}")
async def edit_user(user_id: str, body: UserPatch, admin=Depends(require_admin)):
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            try:
                target = await conn.fetchrow("SELECT * FROM users WHERE id = $1::uuid FOR UPDATE", user_id)
            except Exception:
                target = None
            if target is None:
                raise HTTPException(404, "User not found.")
            losing_admin = target["role"] == "admin" and (
                (body.role is not None and body.role != "admin") or body.disabled is True
            )
            if losing_admin:
                # Serialise concurrent demotions, then make sure someone else can still administer.
                await conn.execute("SELECT 1 FROM users WHERE role = 'admin' FOR UPDATE")
                others = await conn.fetchval(
                    "SELECT count(*) FROM users WHERE role = 'admin' AND id <> $1 AND NOT disabled AND email_verified",
                    target["id"],
                )
                if others == 0:
                    raise HTTPException(409, "This is the only active administrator. Make someone else an administrator first.")
            row = await conn.fetchrow(
                "UPDATE users SET role = COALESCE($2, role), disabled = COALESCE($3, disabled) WHERE id = $1 "
                "RETURNING email, role, disabled",
                target["id"], body.role, body.disabled,
            )
            if body.disabled:
                await conn.execute("DELETE FROM auth_sessions WHERE user_id = $1", target["id"])
    await audit.record(admin, "user.edit", row["email"], body.model_dump(exclude_none=True))
    return _ok({"user": {"id": user_id, "email": row["email"], "role": row["role"], "disabled": row["disabled"]}})


# ---------- unanswered questions and feedback ----------

@router.get("/unanswered")
async def unanswered(status: Literal["open", "resolved"] = "open"):
    rows = await get_pool().fetch(
        """
        SELECT q.id, q.question, q.status, q.created_at, u.name AS asker
        FROM unanswered_questions q LEFT JOIN users u ON u.id = q.user_id
        WHERE q.status = $1 ORDER BY q.created_at DESC LIMIT 200
        """,
        status,
    )
    return _ok({"questions": [
        {"id": r["id"], "question": r["question"], "status": r["status"], "asker": r["asker"],
         "created_at": r["created_at"].isoformat()} for r in rows
    ]})


@router.post("/unanswered/{question_id}/resolve")
async def resolve_unanswered(question_id: int, admin=Depends(require_admin)):
    ok = await get_pool().fetchval(
        "UPDATE unanswered_questions SET status = 'resolved', resolved_by = $2, resolved_at = now() "
        "WHERE id = $1 AND status = 'open' RETURNING 1",
        question_id, admin["id"],
    )
    if not ok:
        raise HTTPException(404, "Question not found or already resolved.")
    await audit.record(admin, "unanswered.resolve", str(question_id))
    return _ok({"status": "resolved"})


@router.get("/feedback")
async def feedback(kind: Literal["helpful", "wrong"] = "wrong"):
    rows = await get_pool().fetch(
        """
        SELECT f.id, f.kind, f.note, f.created_at, a.content AS answer,
               (SELECT q.content FROM messages q WHERE q.conversation_id = a.conversation_id AND q.role = 'user'
                  AND q.created_at <= a.created_at ORDER BY q.created_at DESC LIMIT 1) AS question
        FROM feedback f JOIN messages a ON a.id = f.message_id
        WHERE f.kind = $1 ORDER BY f.created_at DESC LIMIT 200
        """,
        kind,
    )
    return _ok({"feedback": [
        {"id": r["id"], "kind": r["kind"], "note": r["note"], "question": r["question"], "answer": r["answer"],
         "created_at": r["created_at"].isoformat()} for r in rows
    ]})


@router.get("/audit")
async def activity():
    rows = await get_pool().fetch(
        "SELECT actor_email, action, target, created_at FROM audit_log ORDER BY created_at DESC, id DESC LIMIT 200"
    )
    return _ok({"events": [
        {"actor": r["actor_email"], "action": r["action"], "target": r["target"], "at": r["created_at"].isoformat()}
        for r in rows
    ]})
