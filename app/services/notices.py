"""Announcements: validate, publish, deliver to the feed, track who has read, retract.

The feed is the source of truth. Email and phone push (later) only point people back to it, so a
failed email never means a lost notice.
"""

import re
from urllib.parse import urlparse
from uuid import UUID

from app import ratelimit
from app.config import settings
from app.services import org

CATEGORIES = ("general", "academic", "timetable", "exam", "ca", "results", "fees", "welfare", "event")
SCOPE_TYPES = ("university", "college", "department", "course", "class")

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_LINE_ENDS_IN_NUMBER = re.compile(r"(?m)^.*\b\d{1,3}(?:\.\d+)?\s*$")


class NoticeError(Exception):
    def __init__(self, status: int, message: str, **extra):
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra = extra


def clean_text(value: str, *, single_line: bool = False) -> str:
    value = _CONTROL.sub("", value).replace("\r\n", "\n").replace("\r", "\n").strip()
    if single_line:
        value = " ".join(value.split())
    return value


def check_link(url: str | None) -> str | None:
    if not url:
        return None
    url = url.strip()
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise NoticeError(422, "The link must be a full https address.")
    return url


def check_results_rules(category: str, body: str, link: str | None) -> None:
    """Results notices point to the official portal. They never carry individual scores."""
    if category != "results":
        return
    if not link:
        raise NoticeError(422, "A results notice must link to the official results portal.")
    hosts = [h.strip().lower() for h in settings.RESULTS_PORTAL_HOSTS.split(",") if h.strip()]
    if hosts:
        host = (urlparse(link).hostname or "").lower()
        if not any(host == h or host.endswith("." + h) for h in hosts):
            raise NoticeError(422, "A results notice may only link to the official results portal.")
    if len(body) > 500 or len(_LINE_ENDS_IN_NUMBER.findall(body)) >= 3:
        raise NoticeError(422, "Do not post individual scores. Say that results are out and link to the official portal.")


async def resolve_audience(conn, user, scope_type: str, scope_id, level: str | None, *, urgent: bool):
    """Check the sender may post there; return (sender label, role, reach)."""
    if scope_type not in SCOPE_TYPES:
        raise NoticeError(422, "Unknown audience.")
    if scope_type == "university":
        scope_id = None
    elif scope_id is None:
        raise NoticeError(422, "Choose who this is for.")
    found = await org.posting_grant(conn, user, scope_type, scope_id)
    if found is None:
        raise NoticeError(403, "You are not allowed to post to that audience.")
    label, role = found
    if urgent and role != "admin" and role not in org.URGENT_ROLES:
        raise NoticeError(403, "Your role cannot send urgent notices.")
    count = await org.reach(conn, scope_type, scope_id, level, exclude_user=user["id"])
    return label, role, count


def _within_confirmation(confirmed: int | None, actual: int) -> bool:
    if confirmed is None:
        return False
    return abs(confirmed - actual) <= max(2, actual // 10)


async def publish(conn, user, data: dict) -> dict:
    title = clean_text(data["title"], single_line=True)
    body = clean_text(data["body"])
    if len(title) < 3 or len(body) < 3:
        raise NoticeError(422, "Add a title and a message.")
    category, priority = data["category"], data["priority"]
    link = check_link(data.get("link_url"))
    check_results_rules(category, body, link)

    scope_type, scope_id, level = data["scope_type"], data.get("scope_id"), data.get("level") or None
    label, role, count = await resolve_audience(conn, user, scope_type, scope_id, level, urgent=priority == "urgent")
    if count == 0:
        raise NoticeError(422, "No one is in this audience yet.", reach=0)
    if count > settings.CONFIRM_REACH_OVER and not _within_confirmation(data.get("confirm_reach"), count):
        raise NoticeError(409, f"This will reach {count} people. Confirm to send.", reach=count)

    if not ratelimit.allow(f"post:{user['id']}", settings.POST_RATE_LIMIT):
        raise NoticeError(429, "You are posting too fast. Wait a little and try again.")
    if priority == "urgent" and not ratelimit.allow(f"urgent:{user['id']}", settings.URGENT_RATE_LIMIT):
        raise NoticeError(429, "Urgent notices are limited. Use a normal notice, or try again later.")

    row = await conn.fetchrow(
        """
        INSERT INTO announcements (author_id, sender_label, title, body, category, priority, link_url,
                                   scope_type, scope_id, level_filter, audience_size, expires_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12) RETURNING *
        """,
        user["id"], label, title, body, category, priority, link, scope_type,
        None if scope_type == "university" else UUID(str(scope_id)), level, count, data.get("expires_at"),
    )
    return public(row, is_read=False, role=role)


def public(row, *, is_read: bool | None = None, role: str | None = None) -> dict:
    retracted = row["status"] == "retracted"
    out = {
        "id": str(row["id"]),
        "sender": row["sender_label"],
        "title": row["title"],
        "body": "" if retracted else row["body"],
        "category": row["category"],
        "priority": row["priority"],
        "link_url": None if retracted else row["link_url"],
        "scope_type": row["scope_type"],
        "level": row["level_filter"],
        "status": row["status"],
        "created_at": row["created_at"].isoformat(),
        "expires_at": row["expires_at"].isoformat() if row["expires_at"] else None,
    }
    if is_read is not None:
        out["read"] = is_read
    if retracted:
        out["retract_reason"] = row["retract_reason"]
    if role:
        out["sent_as"] = role
    return out


# ---------- reading ----------

_VISIBLE = """
    (a.scope_type = 'university'
     OR (a.scope_type = 'college' AND a.scope_id = $3)
     OR (a.scope_type = 'department' AND a.scope_id = $4)
     OR (a.scope_type = 'course' AND a.scope_id IN
           (SELECT c.course_id FROM class_members m JOIN classes c ON c.id = m.class_id WHERE m.user_id = $1))
     OR (a.scope_type = 'class' AND a.scope_id IN (SELECT class_id FROM class_members WHERE user_id = $1)))
    AND (a.level_filter IS NULL OR a.level_filter = $2)
"""


async def feed(conn, user, *, scope_type: str | None, unread_only: bool, before, limit: int):
    args = [user["id"], user["level"], user["college_id"], user["department_id"]]
    where = [
        _VISIBLE,
        "(a.status = 'published' AND (a.expires_at IS NULL OR a.expires_at > now()) OR (a.status = 'retracted' AND r.read_at IS NOT NULL))",
    ]
    if scope_type:
        args.append(scope_type)
        where.append(f"a.scope_type = ${len(args)}")
    if unread_only:
        where.append("r.read_at IS NULL AND a.status = 'published'")
    if before is not None:
        args.append(before)
        where.append(f"a.created_at < ${len(args)}")
    args.append(limit)
    rows = await conn.fetch(
        f"""
        SELECT a.*, (r.read_at IS NOT NULL) AS is_read
        FROM announcements a LEFT JOIN announcement_reads r ON r.announcement_id = a.id AND r.user_id = $1
        WHERE {' AND '.join(where)} ORDER BY a.created_at DESC LIMIT ${len(args)}
        """,
        *args,
    )
    return [public(r, is_read=r["is_read"]) for r in rows]


async def unread_count(conn, user) -> int:
    return await conn.fetchval(
        f"""
        SELECT count(*) FROM announcements a
        LEFT JOIN announcement_reads r ON r.announcement_id = a.id AND r.user_id = $1
        WHERE {_VISIBLE} AND a.status = 'published' AND (a.expires_at IS NULL OR a.expires_at > now()) AND r.read_at IS NULL
        """,
        user["id"], user["level"], user["college_id"], user["department_id"],
    )


async def visible_to(conn, user, announcement_id) -> bool:
    return bool(
        await conn.fetchval(
            f"SELECT EXISTS (SELECT 1 FROM announcements a WHERE a.id = $5 AND a.status = 'published' AND {_VISIBLE})",
            user["id"], user["level"], user["college_id"], user["department_id"], announcement_id,
        )
    )


async def mark_read(conn, user, announcement_id) -> bool:
    if not await visible_to(conn, user, announcement_id):
        return False
    await conn.execute(
        "INSERT INTO announcement_reads (announcement_id, user_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
        announcement_id, user["id"],
    )
    return True


async def mark_all_read(conn, user) -> int:
    result = await conn.execute(
        f"""
        INSERT INTO announcement_reads (announcement_id, user_id)
        SELECT a.id, $1 FROM announcements a
        WHERE {_VISIBLE} AND a.status = 'published' AND (a.expires_at IS NULL OR a.expires_at > now())
        ON CONFLICT DO NOTHING
        """,
        user["id"], user["level"], user["college_id"], user["department_id"],
    )
    return int(result.rsplit(" ", 1)[-1])


# ---------- senders ----------

async def stats(conn, row) -> dict:
    reached_now = await org.reach(
        conn, row["scope_type"], row["scope_id"], row["level_filter"], exclude_user=row["author_id"]
    )
    reads = await conn.fetchval("SELECT count(*) FROM announcement_reads WHERE announcement_id = $1", row["id"])
    reports = await conn.fetchval("SELECT count(*) FROM announcement_reports WHERE announcement_id = $1", row["id"])
    return {
        "audience_at_posting": row["audience_size"],
        "audience_now": reached_now,
        "read": reads,
        "not_yet_seen": max(reached_now - reads, 0),
        "reports": reports,
    }


async def can_retract(conn, user, row) -> bool:
    if org.is_admin(user) or row["author_id"] == user["id"]:
        return True
    # A person above the author in the same part of the tree can take a post down.
    found = await org.posting_grant(
        conn, user, row["scope_type"], row["scope_id"] if row["scope_type"] != "university" else None
    )
    return found is not None and found[1] in ("lecturer", "dept_officer", "college_officer", "office")
