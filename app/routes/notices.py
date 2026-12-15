"""Announcements: preview, post, read, retract, report."""

from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.db import get_pool
from app.deps import csrf_guard, require_admin, require_user
from app.services import audit, notices, org
from app.services.notices import NoticeError

router = APIRouter(prefix="/api/announcements", dependencies=[Depends(csrf_guard)])

Scope = Literal["university", "college", "department", "course", "class"]
Category = Literal["general", "academic", "timetable", "exam", "ca", "results", "fees", "welfare", "event"]
LEVELS = {"100", "200", "300", "400", "500", "Postgraduate"}


def _uuid(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError:
        raise HTTPException(404, "Not found.")


def _error(exc: NoticeError) -> JSONResponse:
    return JSONResponse({"detail": exc.message, **exc.extra}, status_code=exc.status)


class Audience(BaseModel):
    scope_type: Scope
    scope_id: UUID | None = None
    level: str | None = None


class PostIn(Audience):
    title: str = Field(min_length=3, max_length=120)
    body: str = Field(min_length=3, max_length=5000)
    category: Category = "general"
    priority: Literal["normal", "urgent"] = "normal"
    link_url: str | None = Field(default=None, max_length=500)
    expires_at: datetime | None = None
    confirm_reach: int | None = Field(default=None, ge=0)


def _check_level(level: str | None) -> None:
    if level and level not in LEVELS:
        raise HTTPException(422, "Unknown level.")


@router.post("/preview")
async def preview(body: Audience, user=Depends(require_user)):
    """What a post to this audience would do, without sending anything. Powers 'This will reach N people'."""
    _check_level(body.level)
    async with get_pool().acquire() as conn:
        try:
            label, role, count = await notices.resolve_audience(
                conn, user, body.scope_type, body.scope_id, body.level or None, urgent=False
            )
        except NoticeError as exc:
            return _error(exc)
        can_urgent = role == "admin" or role in org.URGENT_ROLES
    return {
        "reach": count,
        "sender": label,
        "needs_confirmation": count > notices.settings.CONFIRM_REACH_OVER,
        "can_urgent": can_urgent,
    }


@router.post("")
async def post(body: PostIn, user=Depends(require_user)):
    _check_level(body.level)
    if body.expires_at is not None:
        if body.expires_at.tzinfo is None:
            raise HTTPException(422, "Give the expiry time with a time zone.")
        if body.expires_at <= datetime.now(timezone.utc):
            raise HTTPException(422, "The expiry time is in the past.")
    async with get_pool().acquire() as conn, conn.transaction():
        try:
            created = await notices.publish(conn, user, body.model_dump())
        except NoticeError as exc:
            return _error(exc)
        await audit.record(
            user, "announcement.post", created["id"],
            {"scope": body.scope_type, "priority": body.priority, "category": body.category, "as": created["sender"]},
        )
    return created


@router.get("")
async def my_feed(
    user=Depends(require_user),
    scope_type: Scope | None = None,
    unread: bool = False,
    before: datetime | None = None,
    limit: int = Query(30, ge=1, le=100),
):
    async with get_pool().acquire() as conn:
        items = await notices.feed(conn, user, scope_type=scope_type, unread_only=unread, before=before, limit=limit)
        count = await notices.unread_count(conn, user)
    return {"announcements": items, "unread": count}


@router.get("/unread-count")
async def unread(user=Depends(require_user)):
    async with get_pool().acquire() as conn:
        return {"unread": await notices.unread_count(conn, user)}


@router.post("/read-all")
async def read_all(user=Depends(require_user)):
    async with get_pool().acquire() as conn:
        return {"marked": await notices.mark_all_read(conn, user)}


@router.get("/sent")
async def sent(user=Depends(require_user), limit: int = Query(20, ge=1, le=100)):
    """What this person has posted, with how far each post has got."""
    async with get_pool().acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM announcements WHERE author_id = $1 ORDER BY created_at DESC LIMIT $2", user["id"], limit
        )
        return {"announcements": [{**notices.public(r), "stats": await notices.stats(conn, r)} for r in rows]}


@router.get("/reports")
async def reports(admin=Depends(require_admin)):
    rows = await get_pool().fetch(
        """
        SELECT a.id, a.title, a.sender_label, a.status, count(*) AS reports, max(r.created_at) AS latest,
               (array_agg(r.reason ORDER BY r.created_at DESC))[1:3] AS reasons
        FROM announcement_reports r JOIN announcements a ON a.id = r.announcement_id
        GROUP BY a.id ORDER BY max(r.created_at) DESC LIMIT 100
        """
    )
    return {
        "reports": [
            {"id": str(r["id"]), "title": r["title"], "sender": r["sender_label"], "status": r["status"],
             "reports": r["reports"], "latest": r["latest"].isoformat(), "reasons": r["reasons"]}
            for r in rows
        ]
    }


@router.post("/{announcement_id}/read")
async def mark_read(announcement_id: str, user=Depends(require_user)):
    async with get_pool().acquire() as conn:
        if not await notices.mark_read(conn, user, _uuid(announcement_id)):
            raise HTTPException(404, "Not found.")
    return {"status": "read"}


@router.get("/{announcement_id}/stats")
async def one_stats(announcement_id: str, user=Depends(require_user)):
    async with get_pool().acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM announcements WHERE id = $1", _uuid(announcement_id))
        if row is None or not (row["author_id"] == user["id"] or org.is_admin(user) or await notices.can_retract(conn, user, row)):
            raise HTTPException(404, "Not found.")
        return await notices.stats(conn, row)


class Reason(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


@router.post("/{announcement_id}/retract")
async def retract(announcement_id: str, body: Reason, user=Depends(require_user)):
    aid = _uuid(announcement_id)
    async with get_pool().acquire() as conn, conn.transaction():
        row = await conn.fetchrow("SELECT * FROM announcements WHERE id = $1 FOR UPDATE", aid)
        if row is None or not await notices.can_retract(conn, user, row):
            raise HTTPException(404, "Not found.")
        if row["status"] == "retracted":
            return {"status": "retracted"}
        await conn.execute(
            "UPDATE announcements SET status = 'retracted', retracted_by = $2, retracted_at = now(), retract_reason = $3 WHERE id = $1",
            aid, user["id"], notices.clean_text(body.reason, single_line=True),
        )
        await audit.record(user, "announcement.retract", announcement_id, {"reason": body.reason})
    return {"status": "retracted"}


@router.post("/{announcement_id}/report")
async def report(announcement_id: str, body: Reason, user=Depends(require_user)):
    async with get_pool().acquire() as conn:
        aid = _uuid(announcement_id)
        if not await notices.visible_to(conn, user, aid):
            raise HTTPException(404, "Not found.")
        await conn.execute(
            "INSERT INTO announcement_reports (announcement_id, user_id, reason) VALUES ($1, $2, $3) ON CONFLICT DO NOTHING",
            aid, user["id"], notices.clean_text(body.reason, single_line=True),
        )
        await audit.record(user, "announcement.report", announcement_id)
    return {"status": "reported"}
