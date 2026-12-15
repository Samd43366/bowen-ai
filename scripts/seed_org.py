"""Create the fictional "Northgate University" structure so the announcements can be tried out.

    python -m scripts.seed_org

Colleges, departments, offices, a few courses and one class per course for the current session.
Re-running is safe: anything that already exists is left alone. Real structure for a real
university is entered by an administrator in the app, not here.
"""
import asyncio

from app import db
from app.services import org

SESSION = "2026/2027"
OFFICES = ["Registry", "Student Support Services", "Bursary", "Library", "ICT Services"]
TREE = {
    ("College of Computing", "COC"): {
        "Computer Science": [("CSC 201", "Data Structures"), ("CSC 205", "Operating Systems")],
        "Software Engineering": [("SEN 201", "Software Design")],
    },
    ("College of Management and Social Sciences", "CMSS"): {
        "Accounting": [("ACC 201", "Financial Accounting")],
        "Economics": [("ECO 201", "Microeconomics")],
    },
    ("College of Law", "COLAW"): {"Law": [("LAW 101", "Legal Method")]},
}


async def _org(conn, kind, name, short=None, parent=None):
    row = await conn.fetchrow(
        "SELECT id FROM orgs WHERE kind = $1 AND lower(name) = lower($2) AND parent_id IS NOT DISTINCT FROM $3", kind, name, parent
    )
    if row:
        return row["id"]
    return await conn.fetchval(
        "INSERT INTO orgs (kind, name, short_name, parent_id) VALUES ($1, $2, $3, $4) RETURNING id", kind, name, short, parent
    )


async def main() -> None:
    await db.init_pool()
    await db.init_schema()
    made = 0
    async with db.get_pool().acquire() as conn:
        for name in OFFICES:
            await _org(conn, "office", name)
        for (college, short), depts in TREE.items():
            cid = await _org(conn, "college", college, short)
            for dept, courses in depts.items():
                did = await _org(conn, "department", dept, None, cid)
                for code, title in courses:
                    course_id = await conn.fetchval(
                        "INSERT INTO courses (code, title, department_id) VALUES ($1, $2, $3) "
                        "ON CONFLICT (department_id, code) DO UPDATE SET title = EXCLUDED.title RETURNING id",
                        code, title, did,
                    )
                    if not await conn.fetchval("SELECT 1 FROM classes WHERE course_id = $1 AND session = $2", course_id, SESSION):
                        await conn.execute(
                            "INSERT INTO classes (course_id, session, join_code) VALUES ($1, $2, $3)", course_id, SESSION, org.new_join_code()
                        )
                        made += 1
        rows = await conn.fetch(
            "SELECT co.code, cl.join_code FROM classes cl JOIN courses co ON co.id = cl.course_id WHERE cl.session = $1 ORDER BY co.code", SESSION
        )
    await db.close_pool()
    print(f"Northgate University structure is in place ({made} new classes). Class codes for {SESSION}:")
    for r in rows:
        print(f"  {r['code']}: {r['join_code']}")


if __name__ == "__main__":
    asyncio.run(main())
