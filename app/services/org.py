"""The university's structure and who may do what inside it.

Every permission rule lives here, on the server. The pages only show or hide buttons; they are
never trusted to enforce anything.

Roles (a person can hold several, each tied to one place in the tree):

    office           a university-wide sender (Registry, Student Support Services, ...)
    college_officer  a college
    dept_officer     a department
    lecturer         a course
    class_rep        a class (one course in one session)

Posting goes only down the tree. A class rep reaches their class. A lecturer reaches the course and
its classes. A department officer reaches the department, its courses and classes, and so on. An
office, and an administrator, can also reach the whole university.

Granting follows the same tree and is stricter: you can only confirm roles strictly below your own,
inside the place you hold. Offices confirm nobody. College officers and offices are confirmed by an
administrator only.
"""

import secrets
from uuid import UUID

import asyncpg

RANK = {"class_rep": 20, "lecturer": 30, "dept_officer": 40, "college_officer": 50, "office": 60}
ROLE_SCOPE = {
    "office": "office",
    "college_officer": "college",
    "dept_officer": "department",
    "lecturer": "course",
    "class_rep": "class",
}
ROLE_LABEL = {
    "office": "Office",
    "college_officer": "College officer",
    "dept_officer": "Department officer",
    "lecturer": "Lecturer",
    "class_rep": "Class rep",
}
GRANTABLE_BY = {
    "college_officer": {"dept_officer", "lecturer", "class_rep"},
    "dept_officer": {"lecturer", "class_rep"},
    "lecturer": {"class_rep"},
}
# Roles that may mark a post urgent. A class rep cannot.
URGENT_ROLES = {"lecturer", "dept_officer", "college_officer", "office"}

_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I


def new_join_code() -> str:
    return "".join(secrets.choice(_CODE_ALPHABET) for _ in range(8))


def is_admin(user) -> bool:
    return user["role"] == "admin"


# ---------- the tree ----------

async def chain(conn, scope_type: str, scope_id) -> list[tuple[str, str]] | None:
    """The place and everything above it, e.g. class -> course -> department -> college.
    None if the place does not exist or is switched off."""
    sid = UUID(str(scope_id))
    if scope_type == "class":
        r = await conn.fetchrow(
            """
            SELECT cl.id AS class_id, co.id AS course_id, d.id AS dept_id, d.parent_id AS college_id
            FROM classes cl JOIN courses co ON co.id = cl.course_id JOIN orgs d ON d.id = co.department_id
            WHERE cl.id = $1 AND co.active AND d.active
            """,
            sid,
        )
        return None if r is None else [("class", str(r["class_id"])), ("course", str(r["course_id"])),
                                       ("department", str(r["dept_id"])), ("college", str(r["college_id"]))]
    if scope_type == "course":
        r = await conn.fetchrow(
            "SELECT co.id, d.id AS dept_id, d.parent_id AS college_id FROM courses co JOIN orgs d ON d.id = co.department_id "
            "WHERE co.id = $1 AND co.active AND d.active",
            sid,
        )
        return None if r is None else [("course", str(r["id"])), ("department", str(r["dept_id"])), ("college", str(r["college_id"]))]
    if scope_type == "department":
        r = await conn.fetchrow("SELECT id, parent_id FROM orgs WHERE id = $1 AND kind = 'department' AND active", sid)
        return None if r is None else [("department", str(r["id"])), ("college", str(r["parent_id"]))]
    if scope_type in ("college", "office"):
        r = await conn.fetchrow("SELECT id FROM orgs WHERE id = $1 AND kind = $2 AND active", sid, scope_type)
        return None if r is None else [(scope_type, str(r["id"]))]
    return None


async def scope_name(conn, scope_type: str, scope_id) -> str:
    sid = UUID(str(scope_id))
    if scope_type in ("college", "department", "office"):
        r = await conn.fetchrow("SELECT name, short_name FROM orgs WHERE id = $1", sid)
        return (r["short_name"] or r["name"]) if r else "Unknown"
    if scope_type == "course":
        r = await conn.fetchrow("SELECT code FROM courses WHERE id = $1", sid)
        return r["code"] if r else "Unknown"
    if scope_type == "class":
        r = await conn.fetchrow(
            "SELECT co.code, cl.session FROM classes cl JOIN courses co ON co.id = cl.course_id WHERE cl.id = $1", sid
        )
        return f"{r['code']} {r['session']}" if r else "Unknown"
    return "University"


async def active_grants(conn, user_id):
    return await conn.fetch(
        "SELECT * FROM role_grants WHERE user_id = $1 AND status = 'active' ORDER BY requested_at", user_id
    )


# ---------- granting ----------

async def can_grant(conn, granter, role: str, scope_type: str, scope_id) -> bool:
    if ROLE_SCOPE.get(role) != scope_type:
        return False
    target = await chain(conn, scope_type, scope_id)
    if target is None:
        return False
    if is_admin(granter):
        return True
    covered = set(target)
    for g in await active_grants(conn, granter["id"]):
        if role in GRANTABLE_BY.get(g["role"], ()) and (g["scope_type"], str(g["scope_id"])) in covered:
            return True
    return False


async def claims_for_decider(conn, user, status: str = "pending", limit: int = 200):
    """Claims this person is allowed to decide, newest first."""
    rows = await conn.fetch(
        """
        SELECT g.*, u.name AS user_name, u.email AS user_email FROM role_grants g JOIN users u ON u.id = g.user_id
        WHERE g.status = $1 AND g.user_id <> $2 ORDER BY g.requested_at DESC LIMIT $3
        """,
        status, user["id"], limit * 5,
    )
    out = []
    for r in rows:
        if await can_grant(conn, user, r["role"], r["scope_type"], r["scope_id"]):
            out.append(r)
            if len(out) >= limit:
                break
    return out


# ---------- posting ----------

async def posting_grant(conn, user, scope_type: str, scope_id):
    """The role this person can use to post to that audience, as (label, role or None).
    None overall means they may not post there."""
    if scope_type == "university":
        target: list[tuple[str, str]] = []
    else:
        found = await chain(conn, scope_type, scope_id)
        if found is None:
            return None
        target = found
    covered = set(target)
    grants = sorted(await active_grants(conn, user["id"]), key=lambda g: RANK[g["role"]], reverse=True)
    for g in grants:
        if g["role"] == "office":
            if scope_type in ("university", "college", "department"):
                return await scope_name(conn, "office", g["scope_id"]), "office"
        elif scope_type != "university" and (g["scope_type"], str(g["scope_id"])) in covered:
            return f"{ROLE_LABEL[g['role']]}, {await scope_name(conn, g['scope_type'], g['scope_id'])}", g["role"]
    if is_admin(user):
        return "Administrator", "admin"
    return None


async def has_authority(conn, user, scope_type: str, scope_id, min_role: str = "lecturer") -> bool:
    """May this person manage things (courses, classes) at or below that place?"""
    if is_admin(user):
        return await chain(conn, scope_type, scope_id) is not None
    target = await chain(conn, scope_type, scope_id)
    if target is None:
        return False
    covered = set(target)
    for g in await active_grants(conn, user["id"]):
        if g["role"] != "office" and RANK[g["role"]] >= RANK[min_role] and (g["scope_type"], str(g["scope_id"])) in covered:
            return True
    return False


# ---------- audience ----------

def audience_filter(scope_type: str, scope_id, level: str | None, exclude_user=None, start: int = 1):
    """SQL for 'which users does this post reach', over the table alias u. Returns (sql, params)."""
    where = ["u.email_verified", "NOT u.disabled"]
    params: list = []

    def p(value) -> str:
        params.append(value)
        return f"${start + len(params) - 1}"

    if scope_type == "college":
        where.append(f"u.college_id = {p(UUID(str(scope_id)))}")
    elif scope_type == "department":
        where.append(f"u.department_id = {p(UUID(str(scope_id)))}")
    elif scope_type == "course":
        where.append(
            "EXISTS (SELECT 1 FROM class_members m JOIN classes c ON c.id = m.class_id "
            f"WHERE m.user_id = u.id AND c.course_id = {p(UUID(str(scope_id)))})"
        )
    elif scope_type == "class":
        where.append(f"EXISTS (SELECT 1 FROM class_members m WHERE m.user_id = u.id AND m.class_id = {p(UUID(str(scope_id)))})")
    if level:
        where.append(f"u.level = {p(level)}")
    if exclude_user is not None:
        where.append(f"u.id <> {p(exclude_user)}")
    return " AND ".join(where), params


async def reach(conn: asyncpg.Connection, scope_type: str, scope_id, level: str | None, exclude_user=None) -> int:
    sql, params = audience_filter(scope_type, scope_id, level, exclude_user)
    return await conn.fetchval(f"SELECT count(*) FROM users u WHERE {sql}", *params)


async def set_department(conn, user_id, department_id) -> None:
    """Record where a person says they belong. The college follows from the department."""
    if department_id is None:
        await conn.execute("UPDATE users SET department_id = NULL, college_id = NULL WHERE id = $1", user_id)
        return
    row = await conn.fetchrow(
        "SELECT id, name, parent_id FROM orgs WHERE id = $1 AND kind = 'department' AND active", UUID(str(department_id))
    )
    if row is None:
        raise ValueError("Choose a department from the list.")
    await conn.execute(
        "UPDATE users SET department_id = $2, college_id = $3, department = $4 WHERE id = $1",
        user_id, row["id"], row["parent_id"], row["name"],
    )
