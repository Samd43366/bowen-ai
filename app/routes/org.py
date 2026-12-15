"""University structure, classes, and role claims."""

import re
from typing import Literal
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from app import ratelimit
from app.db import get_pool
from app.deps import csrf_guard, require_admin, require_user
from app.services import audit, org

router = APIRouter(dependencies=[Depends(csrf_guard)])

Role = Literal["office", "college_officer", "dept_officer", "lecturer", "class_rep"]


def _uuid(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError:
        raise HTTPException(404, "Not found.")


# ---------- structure ----------

@router.get("/api/org")
async def structure():
    """Colleges with their departments, and the university-wide offices. Public: it is what the
    sign-up form shows."""
    pool = get_pool()
    rows = await pool.fetch("SELECT * FROM orgs WHERE active ORDER BY kind, lower(name)")
    colleges = [
        {"id": str(r["id"]), "name": r["name"], "short_name": r["short_name"], "departments": []}
        for r in rows if r["kind"] == "college"
    ]
    by_id = {c["id"]: c for c in colleges}
    for r in rows:
        if r["kind"] == "department" and str(r["parent_id"]) in by_id:
            by_id[str(r["parent_id"])]["departments"].append(
                {"id": str(r["id"]), "name": r["name"], "short_name": r["short_name"]}
            )
    offices = [{"id": str(r["id"]), "name": r["name"], "short_name": r["short_name"]} for r in rows if r["kind"] == "office"]
    return {"colleges": colleges, "offices": offices}


class OrgIn(BaseModel):
    kind: Literal["college", "department", "office"]
    name: str = Field(min_length=2, max_length=120)
    short_name: str | None = Field(default=None, max_length=24)
    parent_id: UUID | None = None

    @field_validator("name", "short_name")
    @classmethod
    def _strip(cls, v):
        return " ".join(v.split()) if v else v


@router.post("/api/admin/org")
async def create_org(body: OrgIn, admin=Depends(require_admin)):
    if body.kind == "department" and body.parent_id is None:
        raise HTTPException(422, "A department belongs to a college.")
    if body.kind != "department" and body.parent_id is not None:
        raise HTTPException(422, "Only a department has a parent.")
    pool = get_pool()
    if body.parent_id is not None and not await pool.fetchval(
        "SELECT EXISTS (SELECT 1 FROM orgs WHERE id = $1 AND kind = 'college' AND active)", body.parent_id
    ):
        raise HTTPException(422, "Choose a college from the list.")
    try:
        row = await pool.fetchrow(
            "INSERT INTO orgs (kind, name, short_name, parent_id) VALUES ($1, $2, $3, $4) RETURNING *",
            body.kind, body.name, body.short_name, body.parent_id,
        )
    except asyncpg.UniqueViolationError:
        raise HTTPException(409, "That name is already in use.")
    await audit.record(admin, "org.create", str(row["id"]), {"kind": body.kind, "name": body.name})
    return {"id": str(row["id"]), "kind": row["kind"], "name": row["name"], "short_name": row["short_name"]}


class OrgPatch(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    short_name: str | None = Field(default=None, max_length=24)
    active: bool | None = None


@router.patch("/api/admin/org/{org_id}")
async def edit_org(org_id: str, body: OrgPatch, admin=Depends(require_admin)):
    oid = _uuid(org_id)
    pool = get_pool()
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow("SELECT * FROM orgs WHERE id = $1 FOR UPDATE", oid)
        if row is None:
            raise HTTPException(404, "Not found.")
        name = " ".join(body.name.split()) if body.name else row["name"]
        short = body.short_name if body.short_name is not None else row["short_name"]
        active = row["active"] if body.active is None else body.active
        try:
            await conn.execute("UPDATE orgs SET name = $2, short_name = $3, active = $4 WHERE id = $1", oid, name, short, active)
        except asyncpg.UniqueViolationError:
            raise HTTPException(409, "That name is already in use.")
        if row["kind"] == "college" and body.active is False:
            await conn.execute("UPDATE orgs SET active = false WHERE parent_id = $1", oid)
    await audit.record(admin, "org.edit", org_id, body.model_dump(exclude_none=True))
    return {"status": "saved"}


# ---------- courses and classes ----------

@router.get("/api/org/courses")
async def list_courses(department_id: str):
    rows = await get_pool().fetch(
        "SELECT id, code, title FROM courses WHERE department_id = $1 AND active ORDER BY code", _uuid(department_id)
    )
    return {"courses": [{"id": str(r["id"]), "code": r["code"], "title": r["title"]} for r in rows]}


class CourseIn(BaseModel):
    code: str = Field(min_length=3, max_length=16)
    title: str = Field(min_length=2, max_length=120)
    department_id: UUID

    @field_validator("code")
    @classmethod
    def _code(cls, v):
        v = " ".join(v.upper().split())
        if not re.fullmatch(r"[A-Z0-9 ]{3,16}", v):
            raise ValueError("Use letters and numbers, for example CSC 201.")
        return v

    @field_validator("title")
    @classmethod
    def _title(cls, v):
        return " ".join(v.split())


@router.post("/api/courses")
async def create_course(body: CourseIn, user=Depends(require_user)):
    async with get_pool().acquire() as conn:
        if not await org.has_authority(conn, user, "department", body.department_id, "dept_officer"):
            raise HTTPException(403, "Only an administrator or an officer of that department or college can add courses.")
        try:
            row = await conn.fetchrow(
                "INSERT INTO courses (code, title, department_id) VALUES ($1, $2, $3) RETURNING *",
                body.code, body.title, body.department_id,
            )
        except asyncpg.UniqueViolationError:
            raise HTTPException(409, "That course code already exists in this department.")
    await audit.record(user, "course.create", str(row["id"]), {"code": body.code})
    return {"id": str(row["id"]), "code": row["code"], "title": row["title"]}


class ClassIn(BaseModel):
    course_id: UUID
    session: str = Field(pattern=r"^\d{4}/\d{4}$")


async def _class_view(conn, row) -> dict:
    return {
        "id": str(row["id"]),
        "course_id": str(row["course_id"]),
        "code": row["code"],
        "title": row["title"],
        "session": row["session"],
        "members": row["members"],
        "join_code": row["join_code"],
    }


_CLASS_SELECT = """
    SELECT cl.id, cl.course_id, cl.session, cl.join_code, co.code, co.title,
           (SELECT count(*) FROM class_members m WHERE m.class_id = cl.id) AS members
    FROM classes cl JOIN courses co ON co.id = cl.course_id JOIN orgs d ON d.id = co.department_id
"""


@router.post("/api/classes")
async def create_class(body: ClassIn, user=Depends(require_user)):
    async with get_pool().acquire() as conn:
        if not await org.has_authority(conn, user, "course", body.course_id, "lecturer"):
            raise HTTPException(403, "Only that course's lecturer, or an officer above them, can open a class.")
        for _ in range(5):
            try:
                cid = await conn.fetchval(
                    "INSERT INTO classes (course_id, session, join_code, created_by) VALUES ($1, $2, $3, $4) RETURNING id",
                    body.course_id, body.session, org.new_join_code(), user["id"],
                )
                break
            except asyncpg.UniqueViolationError as exc:
                if "join_code" not in str(exc):
                    raise HTTPException(409, "That class already exists for this session.")
        else:
            raise HTTPException(503, "Could not create a class code. Try again.")
        row = await conn.fetchrow(_CLASS_SELECT + " WHERE cl.id = $1", cid)
        await audit.record(user, "class.create", str(cid), {"course": row["code"], "session": body.session})
        return await _class_view(conn, row)


@router.get("/api/classes/managed")
async def managed_classes(user=Depends(require_user)):
    """Classes this person can see the join code for: those at or below any role they hold."""
    async with get_pool().acquire() as conn:
        if org.is_admin(user):
            rows = await conn.fetch(_CLASS_SELECT + " ORDER BY co.code, cl.session DESC LIMIT 500")
        else:
            grants = await org.active_grants(conn, user["id"])
            ids = {t: [g["scope_id"] for g in grants if g["scope_type"] == t] for t in ("class", "course", "department", "college")}
            rows = await conn.fetch(
                _CLASS_SELECT
                + " WHERE cl.id = ANY($1) OR co.id = ANY($2) OR co.department_id = ANY($3) OR d.parent_id = ANY($4)"
                " ORDER BY co.code, cl.session DESC LIMIT 500",
                ids["class"], ids["course"], ids["department"], ids["college"],
            )
        return {"classes": [await _class_view(conn, r) for r in rows]}


@router.get("/api/classes/mine")
async def my_classes(user=Depends(require_user)):
    rows = await get_pool().fetch(
        """
        SELECT cl.id, co.code, co.title, cl.session FROM class_members m
        JOIN classes cl ON cl.id = m.class_id JOIN courses co ON co.id = cl.course_id
        WHERE m.user_id = $1 ORDER BY co.code
        """,
        user["id"],
    )
    return {"classes": [{"id": str(r["id"]), "code": r["code"], "title": r["title"], "session": r["session"]} for r in rows]}


class JoinIn(BaseModel):
    code: str = Field(min_length=4, max_length=16)


@router.post("/api/classes/join")
async def join_class(body: JoinIn, user=Depends(require_user)):
    if not ratelimit.allow(f"join:{user['id']}", "10/minute"):
        raise HTTPException(429, "Too many tries. Wait a minute.")
    code = re.sub(r"[^A-Za-z0-9]", "", body.code).upper()
    pool = get_pool()
    row = await pool.fetchrow(
        """
        SELECT cl.id, co.code, co.title, cl.session FROM classes cl JOIN courses co ON co.id = cl.course_id
        JOIN orgs d ON d.id = co.department_id WHERE cl.join_code = $1 AND co.active AND d.active
        """,
        code,
    )
    if row is None:
        raise HTTPException(404, "That class code was not found. Check it with your lecturer or class rep.")
    await pool.execute(
        "INSERT INTO class_members (class_id, user_id) VALUES ($1, $2) ON CONFLICT DO NOTHING", row["id"], user["id"]
    )
    return {"id": str(row["id"]), "code": row["code"], "title": row["title"], "session": row["session"]}


@router.delete("/api/classes/{class_id}/membership")
async def leave_class(class_id: str, user=Depends(require_user)):
    await get_pool().execute("DELETE FROM class_members WHERE class_id = $1 AND user_id = $2", _uuid(class_id), user["id"])
    return {"status": "left"}


# ---------- role claims ----------

async def _describe(conn, row) -> dict:
    return {
        "id": str(row["id"]),
        "user_id": str(row["user_id"]),
        "role": row["role"],
        "role_label": org.ROLE_LABEL[row["role"]],
        "scope_type": row["scope_type"],
        "scope_id": str(row["scope_id"]),
        "scope_name": await org.scope_name(conn, row["scope_type"], row["scope_id"]),
        "status": row["status"],
        "note": row["note"],
        "requested_at": row["requested_at"].isoformat(),
        "decided_at": row["decided_at"].isoformat() if row["decided_at"] else None,
    }


class ClaimIn(BaseModel):
    role: Role
    scope_id: UUID
    note: str | None = Field(default=None, max_length=300)


@router.post("/api/roles/claims")
async def claim_role(body: ClaimIn, user=Depends(require_user)):
    """Ask for a role. Nothing changes for the person until someone with authority confirms it."""
    if not ratelimit.allow(f"claim:{user['id']}", "10/hour"):
        raise HTTPException(429, "Too many requests. Try again later.")
    scope_type = org.ROLE_SCOPE[body.role]
    async with get_pool().acquire() as conn:
        if await org.chain(conn, scope_type, body.scope_id) is None:
            raise HTTPException(422, "Choose the place from the list.")
        pending = await conn.fetchval("SELECT count(*) FROM role_grants WHERE user_id = $1 AND status = 'pending'", user["id"])
        if pending >= 5:
            raise HTTPException(429, "You already have five requests waiting. Wait for a decision.")
        try:
            row = await conn.fetchrow(
                "INSERT INTO role_grants (user_id, role, scope_type, scope_id, note) VALUES ($1, $2, $3, $4, $5) RETURNING *",
                user["id"], body.role, scope_type, body.scope_id, " ".join(body.note.split()) if body.note else None,
            )
        except asyncpg.UniqueViolationError:
            raise HTTPException(409, "You already have this role, or have asked for it.")
        await audit.record(user, "role.claim", str(row["id"]), {"role": body.role, "scope": str(body.scope_id)})
        return await _describe(conn, row)


@router.get("/api/roles/mine")
async def my_roles(user=Depends(require_user)):
    async with get_pool().acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM role_grants WHERE user_id = $1 AND status IN ('pending', 'active') ORDER BY requested_at DESC", user["id"]
        )
        return {"roles": [await _describe(conn, r) for r in rows]}


@router.get("/api/roles/pending")
async def pending_claims(user=Depends(require_user)):
    async with get_pool().acquire() as conn:
        rows = await org.claims_for_decider(conn, user)
        out = []
        for r in rows:
            d = await _describe(conn, r)
            d["user_name"], d["user_email"] = r["user_name"], r["user_email"]
            out.append(d)
        return {"claims": out}


@router.get("/api/roles/directory")
async def role_directory(admin=Depends(require_admin)):
    async with get_pool().acquire() as conn:
        rows = await conn.fetch(
            "SELECT g.*, u.name AS user_name, u.email AS user_email FROM role_grants g JOIN users u ON u.id = g.user_id "
            "WHERE g.status = 'active' ORDER BY g.decided_at DESC NULLS LAST LIMIT 500"
        )
        out = []
        for r in rows:
            d = await _describe(conn, r)
            d["user_name"], d["user_email"] = r["user_name"], r["user_email"]
            out.append(d)
        return {"roles": out}


class Decision(BaseModel):
    note: str | None = Field(default=None, max_length=300)


async def _decide(user, grant_id: str, *, to: str, from_status: str, action: str):
    gid = _uuid(grant_id)
    async with get_pool().acquire() as conn, conn.transaction():
        row = await conn.fetchrow("SELECT * FROM role_grants WHERE id = $1 FOR UPDATE", gid)
        if row is None or row["status"] != from_status:
            raise HTTPException(404, "That request is no longer waiting.")
        stepping_down = to == "revoked" and row["user_id"] == user["id"]
        if row["user_id"] == user["id"] and not stepping_down:
            raise HTTPException(403, "Someone else has to decide your request.")
        if not stepping_down and not await org.can_grant(conn, user, row["role"], row["scope_type"], row["scope_id"]):
            raise HTTPException(403, "You do not have authority over that role.")
        row = await conn.fetchrow(
            "UPDATE role_grants SET status = $2, decided_by = $3, decided_at = now() WHERE id = $1 RETURNING *",
            gid, to, user["id"],
        )
        await audit.record(user, action, grant_id, {"role": row["role"], "for": str(row["user_id"])})
        return await _describe(conn, row)


@router.post("/api/roles/{grant_id}/approve")
async def approve(grant_id: str, user=Depends(require_user)):
    return await _decide(user, grant_id, to="active", from_status="pending", action="role.approve")


@router.post("/api/roles/{grant_id}/reject")
async def reject(grant_id: str, user=Depends(require_user)):
    return await _decide(user, grant_id, to="rejected", from_status="pending", action="role.reject")


@router.post("/api/roles/{grant_id}/revoke")
async def revoke(grant_id: str, user=Depends(require_user)):
    return await _decide(user, grant_id, to="revoked", from_status="active", action="role.revoke")
