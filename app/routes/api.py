import hashlib
import json
import logging
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator

from app.config import settings
from app.limiter import limiter
from app.services import rag, sessions
from app.services.ingest import IngestError, ingest
from app.services.parsing import ALLOWED_EXTENSIONS, ParseError, extract_text, sanitize_filename
from app.services.retrieval import delete_document, list_documents
from app.services.sessions import DEMO_OWNER

log = logging.getLogger("bowenai.api")
router = APIRouter(prefix="/api")
_NO_STORE = {"Cache-Control": "no-store"}


def json_no_store(content, status_code: int = 200) -> JSONResponse:
    return JSONResponse(content, status_code=status_code, headers=_NO_STORE)


# ---------- identity ----------

async def optional_owner(x_session_token: str | None = Header(default=None)) -> str:
    """Anonymous callers search the shared demo library only. A token adds that session's uploads."""
    if x_session_token is None:
        return DEMO_OWNER
    owner = await sessions.resolve(x_session_token)
    if owner is None:
        raise HTTPException(401, "Your session expired. Reload the page to start a new one.")
    return owner


async def required_owner(x_session_token: str | None = Header(default=None)) -> str:
    if x_session_token is None:
        raise HTTPException(401, "Start a session first.")
    owner = await sessions.resolve(x_session_token)
    if owner is None:
        raise HTTPException(401, "Your session expired. Reload the page to start a new one.")
    return owner


# ---------- schemas ----------

class Turn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=2000)


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=settings.MAX_QUESTION_CHARS)
    history: list[Turn] = Field(default_factory=list, max_length=12)

    @field_validator("question")
    @classmethod
    def _not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("question is empty")
        return v


# ---------- routes ----------

@router.get("/config")
async def public_config():
    return {
        "app_name": settings.APP_NAME,
        "org_name": settings.ORG_NAME,
        "demo_note": settings.DEMO_NOTE,
        "disclaimer": settings.DISCLAIMER,
        "example_questions": settings.example_questions,
        "limits": {
            "max_upload_bytes": settings.MAX_UPLOAD_BYTES,
            "max_docs": settings.MAX_DOCS_PER_SESSION,
            "session_ttl_hours": settings.SESSION_TTL_HOURS,
            "max_question_chars": settings.MAX_QUESTION_CHARS,
            "extensions": sorted(ALLOWED_EXTENSIONS),
        },
    }


@router.post("/session", status_code=201)
@limiter.limit(settings.SESSION_RATE_LIMIT)
async def start_session(request: Request):
    token, expires = await sessions.create_session()
    return json_no_store({"token": token, "expires_at": expires.isoformat()}, status_code=201)


@router.delete("/session", status_code=204)
async def end_session(owner: str = Depends(required_owner)):
    await sessions.delete_owner_data(owner)
    return Response(status_code=204, headers=_NO_STORE)


@router.get("/documents")
async def documents(owner: str = Depends(optional_owner)):
    return json_no_store({"documents": await list_documents(owner)})


@router.post("/documents", status_code=201)
@limiter.limit(settings.UPLOAD_RATE_LIMIT)
async def upload(request: Request, file: UploadFile = File(...), owner: str = Depends(required_owner)):
    name = sanitize_filename(file.filename)
    data = bytearray()
    while chunk := await file.read(65536):
        data.extend(chunk)
        if len(data) > settings.MAX_UPLOAD_BYTES:
            raise HTTPException(413, f"File is larger than {settings.MAX_UPLOAD_BYTES // 1_000_000} MB.")
    if not data:
        raise HTTPException(422, "The file is empty.")
    try:
        text = await extract_text(name, bytes(data))
        result = await ingest(
            owner=owner,
            title=name,
            doc_key="U-" + hashlib.sha256(bytes(data)).hexdigest()[:12],
            text=text,
            filename=name,
            size_bytes=len(data),
        )
    except ParseError as exc:
        raise HTTPException(exc.status, exc.message)
    except IngestError as exc:
        raise HTTPException(exc.status, exc.message)
    return json_no_store(result, status_code=201)


@router.delete("/documents/{doc_id}", status_code=204)
async def remove_document(doc_id: str, owner: str = Depends(required_owner)):
    try:
        UUID(doc_id)
    except ValueError:
        raise HTTPException(404, "Document not found.")
    if not await delete_document(owner, doc_id):
        raise HTTPException(404, "Document not found.")
    return Response(status_code=204, headers=_NO_STORE)


@router.post("/ask")
@limiter.limit(settings.ASK_RATE_LIMIT)
async def ask(request: Request, payload: AskRequest, owner: str = Depends(optional_owner)):
    history = [t.model_dump() for t in payload.history]

    async def stream():
        async for event in rag.answer_stream(payload.question, history, owner):
            yield json.dumps(event, ensure_ascii=False) + "\n"

    return StreamingResponse(
        stream(),
        media_type="application/x-ndjson",
        headers={**_NO_STORE, "X-Accel-Buffering": "no"},
    )
