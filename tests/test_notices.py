"""Roles, posting rules and the feed. Most of these try to break the rules on purpose."""

from types import SimpleNamespace

import pytest

from app.config import settings
from app.db import get_pool
from tests.conftest import sign_up

PW = "correct horse battery"


async def _make_user(make_client, outbox, email, name, dept_id=None, level=None):
    c = make_client()
    body = {"name": name, "email": email, "password": PW}
    if dept_id:
        body["department_id"] = dept_id
    if level:
        body["level"] = level
    r = await c.post("/api/auth/register", json=body)
    assert r.status_code == 200, r.text
    r = await c.post("/api/auth/verify", json={"email": email, "code": outbox[-1]["code"]})
    assert r.status_code == 200, r.text
    return c, r.json()["user"]["id"]


async def _grant(user_id, role, scope_type, scope_id):
    await get_pool().execute(
        "INSERT INTO role_grants (user_id, role, scope_type, scope_id, status, decided_at) VALUES ($1, $2, $3, $4, 'active', now())",
        user_id, role, scope_type, scope_id,
    )


@pytest.fixture
async def w(make_client, outbox, monkeypatch):
    """A small university: two colleges, a course with one class, and one person per role."""
    monkeypatch.setattr(settings, "ADMIN_EMAILS", "boss@example.com")
    admin, admin_id = await _make_user(make_client, outbox, "boss@example.com", "The Boss")

    async def org(kind, name, short=None, parent=None):
        r = await admin.post("/api/admin/org", json={"kind": kind, "name": name, "short_name": short, "parent_id": parent})
        assert r.status_code == 200, r.text
        return r.json()["id"]

    coccs = await org("college", "College of Computing and Communication Studies", "COCCS")
    colaw = await org("college", "College of Law", "COLAW")
    cs = await org("department", "Computer Science", None, coccs)
    law = await org("department", "Law", None, colaw)
    registry = await org("office", "Registry")

    async def course(code, title, dept):
        r = await admin.post("/api/courses", json={"code": code, "title": title, "department_id": dept})
        assert r.status_code == 200, r.text
        return r.json()["id"]

    csc201 = await course("CSC 201", "Data Structures", cs)
    csc205 = await course("CSC 205", "Operating Systems", cs)
    law101 = await course("LAW 101", "Legal Method", law)

    async def klass(course_id):
        r = await admin.post("/api/classes", json={"course_id": course_id, "session": "2026/2027"})
        assert r.status_code == 200, r.text
        return r.json()

    k201, k205, klaw = await klass(csc201), await klass(csc205), await klass(law101)

    dean, dean_id = await _make_user(make_client, outbox, "dean@example.com", "Dean Coccs")
    law_dean, law_dean_id = await _make_user(make_client, outbox, "lawdean@example.com", "Dean Law")
    hod, hod_id = await _make_user(make_client, outbox, "hod@example.com", "Head Of Cs")
    lect, lect_id = await _make_user(make_client, outbox, "lect@example.com", "Lecturer One")
    rep, rep_id = await _make_user(make_client, outbox, "rep@example.com", "Class Rep")
    reg, reg_id = await _make_user(make_client, outbox, "reg@example.com", "Registry Clerk")
    s1, s1_id = await _make_user(make_client, outbox, "s1@example.com", "Student One", cs, "200")
    s2, s2_id = await _make_user(make_client, outbox, "s2@example.com", "Student Two", law, "100")
    s3, s3_id = await _make_user(make_client, outbox, "s3@example.com", "Student Three", cs, "300")
    nobody, nobody_id = await _make_user(make_client, outbox, "nobody@example.com", "Plain Student")

    await _grant(dean_id, "college_officer", "college", coccs)
    await _grant(law_dean_id, "college_officer", "college", colaw)
    await _grant(hod_id, "dept_officer", "department", cs)
    await _grant(lect_id, "lecturer", "course", csc201)
    await _grant(rep_id, "class_rep", "class", k201["id"])
    await _grant(reg_id, "office", "office", registry)

    assert (await s1.post("/api/classes/join", json={"code": k201["join_code"]})).status_code == 200
    assert (await s2.post("/api/classes/join", json={"code": klaw["join_code"]})).status_code == 200
    assert (await s3.post("/api/classes/join", json={"code": k205["join_code"]})).status_code == 200

    return SimpleNamespace(
        admin=admin, dean=dean, law_dean=law_dean, hod=hod, lect=lect, rep=rep, reg=reg, s1=s1, s2=s2, s3=s3, nobody=nobody,
        ids=SimpleNamespace(
            coccs=coccs, colaw=colaw, cs=cs, law=law, registry=registry, csc201=csc201, csc205=csc205, law101=law101,
            k201=k201["id"], k205=k205["id"], klaw=klaw["id"], k201_code=k201["join_code"],
            rep=rep_id, lect=lect_id, s1=s1_id, nobody=nobody_id,
        ),
    )


def note(scope_type, scope_id=None, **extra):
    return {"title": "Test notice", "body": "Something to know.", "scope_type": scope_type, "scope_id": scope_id, **extra}


# ---------- structure ----------

async def test_structure_is_public_and_only_admin_can_change_it(w, client):
    tree = (await client.get("/api/org")).json()
    names = {c["short_name"]: c for c in tree["colleges"]}
    assert set(names) == {"COCCS", "COLAW"}
    assert [d["name"] for d in names["COCCS"]["departments"]] == ["Computer Science"]
    assert [o["name"] for o in tree["offices"]] == ["Registry"]
    for who in (w.dean, w.lect, w.s1):
        r = await who.post("/api/admin/org", json={"kind": "college", "name": "College of Nothing"})
        assert r.status_code == 403
    r = await w.admin.post("/api/admin/org", json={"kind": "department", "name": "Orphan"})
    assert r.status_code == 422


async def test_signing_up_with_a_department_sets_the_college(w):
    me = (await w.s1.get("/api/auth/me")).json()["user"]
    assert me["department_id"] == w.ids.cs and me["college_id"] == w.ids.coccs and me["department"] == "Computer Science"


async def test_a_made_up_department_is_rejected(make_client, outbox, w):
    c = make_client()
    r = await c.post(
        "/api/auth/register",
        json={"name": "Fake One", "email": "fake@example.com", "password": PW, "department_id": "00000000-0000-0000-0000-000000000000"},
    )
    assert r.status_code == 422


# ---------- claims and granting ----------

async def test_a_claim_gives_no_power_until_someone_confirms_it(w):
    r = await w.nobody.post("/api/roles/claims", json={"role": "lecturer", "scope_id": w.ids.csc205})
    assert r.status_code == 200 and r.json()["status"] == "pending"
    claim = r.json()["id"]
    assert (await w.nobody.post("/api/announcements", json=note("course", w.ids.csc205))).status_code == 403
    # cannot approve itself, and a lecturer of another course cannot approve it
    assert (await w.nobody.post(f"/api/roles/{claim}/approve")).status_code == 403
    assert (await w.lect.post(f"/api/roles/{claim}/approve")).status_code == 403
    assert (await w.law_dean.post(f"/api/roles/{claim}/approve")).status_code == 403
    assert (await w.nobody.post("/api/announcements", json=note("course", w.ids.csc205))).status_code == 403
    # the college officer of that college can
    assert claim in [c["id"] for c in (await w.dean.get("/api/roles/pending")).json()["claims"]]
    assert (await w.dean.post(f"/api/roles/{claim}/approve")).status_code == 200
    r = await w.nobody.post("/api/announcements", json=note("course", w.ids.csc205))
    assert r.status_code == 200 and r.json()["sender"] == "Lecturer, CSC 205"


async def test_pending_list_only_shows_claims_you_can_decide(w):
    await w.nobody.post("/api/roles/claims", json={"role": "lecturer", "scope_id": w.ids.csc205})
    await w.nobody.post("/api/roles/claims", json={"role": "class_rep", "scope_id": w.ids.klaw})
    await w.nobody.post("/api/roles/claims", json={"role": "college_officer", "scope_id": w.ids.coccs})
    seen = lambda r: sorted(c["role"] for c in r.json()["claims"])  # noqa: E731
    assert seen(await w.admin.get("/api/roles/pending")) == ["class_rep", "college_officer", "lecturer"]
    assert seen(await w.dean.get("/api/roles/pending")) == ["lecturer"]
    assert seen(await w.law_dean.get("/api/roles/pending")) == ["class_rep"]
    assert seen(await w.hod.get("/api/roles/pending")) == ["lecturer"]
    assert seen(await w.reg.get("/api/roles/pending")) == []
    assert seen(await w.s1.get("/api/roles/pending")) == []


async def test_nobody_can_grant_upwards_sideways_or_outside_their_place(w):
    ask = lambda c, role, sid: c.post("/api/roles/claims", json={"role": role, "scope_id": sid})  # noqa: E731
    approve = lambda c, claim: c.post(f"/api/roles/{claim.json()['id']}/approve")  # noqa: E731

    c = await ask(w.s2, "dept_officer", w.ids.cs)
    assert (await approve(w.lect, c)).status_code == 403  # lecturer cannot confirm a department officer
    assert (await approve(w.rep, c)).status_code == 403
    assert (await approve(w.law_dean, c)).status_code == 403  # wrong college
    assert (await approve(w.dean, c)).status_code == 200

    c = await ask(w.nobody, "college_officer", w.ids.colaw)
    assert (await approve(w.hod, c)).status_code == 403  # only an administrator confirms college officers
    assert (await approve(w.law_dean, c)).status_code == 403
    assert (await approve(w.dean, c)).status_code == 403

    c = await ask(w.nobody, "office", w.ids.registry)
    assert (await approve(w.reg, c)).status_code == 403  # offices confirm nobody, not even offices
    assert (await approve(w.dean, c)).status_code == 403
    assert (await approve(w.admin, c)).status_code == 200

    c = await ask(w.s1, "class_rep", w.ids.k205)
    assert (await approve(w.lect, c)).status_code == 403  # lecturer of CSC 201, not CSC 205
    assert (await approve(w.hod, c)).status_code == 200  # head of the department


async def test_lecturer_can_confirm_a_class_rep_for_their_own_class(w):
    c = await w.s1.post("/api/roles/claims", json={"role": "class_rep", "scope_id": w.ids.k201})
    assert (await w.lect.post(f"/api/roles/{c.json()['id']}/approve")).status_code == 200


async def test_claim_validation(w):
    r = await w.s1.post("/api/roles/claims", json={"role": "lecturer", "scope_id": "00000000-0000-0000-0000-000000000000"})
    assert r.status_code == 422
    # a lecturer claim must point at a course, not a department
    r = await w.s1.post("/api/roles/claims", json={"role": "lecturer", "scope_id": w.ids.cs})
    assert r.status_code == 422
    assert (await w.s1.post("/api/roles/claims", json={"role": "lecturer", "scope_id": w.ids.csc205})).status_code == 200
    assert (await w.s1.post("/api/roles/claims", json={"role": "lecturer", "scope_id": w.ids.csc205})).status_code == 409
    r = await w.lect.post("/api/roles/claims", json={"role": "lecturer", "scope_id": w.ids.csc201})
    assert r.status_code == 409  # already holds it


async def test_at_most_five_claims_wait_at_once(w):
    codes = [w.ids.csc201, w.ids.csc205, w.ids.law101]
    made = 0
    for role, sid in [("lecturer", s) for s in codes] + [("class_rep", w.ids.k201), ("class_rep", w.ids.k205), ("class_rep", w.ids.klaw)]:
        r = await w.nobody.post("/api/roles/claims", json={"role": role, "scope_id": sid})
        made += r.status_code == 200
    assert made == 5


async def test_a_rejected_or_revoked_role_cannot_post(w):
    ok = await w.rep.post("/api/announcements", json=note("class", w.ids.k201))
    assert ok.status_code == 200
    rows = await get_pool().fetch("SELECT id FROM role_grants WHERE user_id = $1", w.ids.rep)
    gid = str(rows[0]["id"])
    assert (await w.s1.post(f"/api/roles/{gid}/revoke")).status_code == 403
    assert (await w.lect.post(f"/api/roles/{gid}/revoke")).status_code == 200
    assert (await w.rep.post("/api/announcements", json=note("class", w.ids.k201))).status_code == 403


async def test_people_can_step_down_from_their_own_role(w):
    gid = str((await get_pool().fetchrow("SELECT id FROM role_grants WHERE user_id = $1", w.ids.rep))["id"])
    assert (await w.rep.post(f"/api/roles/{gid}/revoke")).status_code == 200
    assert (await w.rep.post("/api/announcements", json=note("class", w.ids.k201))).status_code == 403


async def test_directory_is_for_admins(w):
    assert (await w.dean.get("/api/roles/directory")).status_code == 403
    roles = (await w.admin.get("/api/roles/directory")).json()["roles"]
    assert {r["role"] for r in roles} == {"college_officer", "dept_officer", "lecturer", "class_rep", "office"}


# ---------- who may post where ----------

CASES = [
    # (who, scope_type, which id, allowed)
    ("rep", "class", "k201", True),
    ("rep", "class", "k205", False),
    ("rep", "course", "csc201", False),
    ("rep", "department", "cs", False),
    ("rep", "college", "coccs", False),
    ("rep", "university", None, False),
    ("lect", "class", "k201", True),
    ("lect", "course", "csc201", True),
    ("lect", "class", "k205", False),
    ("lect", "course", "csc205", False),
    ("lect", "department", "cs", False),
    ("lect", "university", None, False),
    ("hod", "department", "cs", True),
    ("hod", "course", "csc205", True),
    ("hod", "class", "k205", True),
    ("hod", "department", "law", False),
    ("hod", "college", "coccs", False),
    ("hod", "university", None, False),
    ("dean", "college", "coccs", True),
    ("dean", "department", "cs", True),
    ("dean", "class", "k201", True),
    ("dean", "college", "colaw", False),
    ("dean", "course", "law101", False),
    ("dean", "university", None, False),
    ("reg", "university", None, True),
    ("reg", "college", "colaw", True),
    ("reg", "department", "cs", True),
    ("reg", "course", "csc201", False),
    ("reg", "class", "k201", False),
    ("admin", "university", None, True),
    ("admin", "class", "klaw", True),
    ("nobody", "university", None, False),
    ("nobody", "class", "k201", False),
    ("s1", "class", "k201", False),
]


@pytest.mark.parametrize("who,scope,key,allowed", CASES)
async def test_posting_authority(w, who, scope, key, allowed):
    sid = getattr(w.ids, key) if key else None
    client = getattr(w, who)
    r = await client.post("/api/announcements", json=note(scope, sid))
    if allowed:
        assert r.status_code == 200, r.text
    else:
        assert r.status_code == 403, r.text
    p = await client.post("/api/announcements/preview", json={"scope_type": scope, "scope_id": sid})
    assert (p.status_code == 200) == allowed


async def test_sender_label_names_the_role_and_place(w):
    labels = {
        "rep": ("class", "k201", "Class rep, CSC 201 2026/2027"),
        "hod": ("department", "cs", "Department officer, Computer Science"),
        "dean": ("college", "coccs", "College officer, COCCS"),
        "reg": ("university", None, "Registry"),
        "admin": ("university", None, "Administrator"),
    }
    for who, (scope, key, label) in labels.items():
        r = await getattr(w, who).post("/api/announcements", json=note(scope, getattr(w.ids, key) if key else None))
        assert r.json()["sender"] == label


async def test_the_sender_label_cannot_be_chosen_by_the_sender(w):
    r = await w.rep.post(
        "/api/announcements", json=note("class", w.ids.k201, sender_label="Senate", sender="Registry", author_id=w.ids.lect)
    )
    assert r.status_code == 200 and r.json()["sender"] == "Class rep, CSC 201 2026/2027"
    row = await get_pool().fetchrow("SELECT author_id, sender_label FROM announcements")
    assert str(row["author_id"]) == w.ids.rep


async def test_class_reps_cannot_send_urgent_notices(w):
    assert (await w.rep.post("/api/announcements", json=note("class", w.ids.k201, priority="urgent"))).status_code == 403
    assert (await w.lect.post("/api/announcements", json=note("class", w.ids.k201, priority="urgent"))).status_code == 200


async def test_urgent_notices_are_rate_limited(w, monkeypatch):
    monkeypatch.setattr(settings, "URGENT_RATE_LIMIT", "1/hour")
    assert (await w.lect.post("/api/announcements", json=note("class", w.ids.k201, priority="urgent"))).status_code == 200
    r = await w.lect.post("/api/announcements", json=note("class", w.ids.k201, priority="urgent"))
    assert r.status_code == 429
    assert (await w.lect.post("/api/announcements", json=note("class", w.ids.k201))).status_code == 200


async def test_posting_is_rate_limited(w, monkeypatch):
    monkeypatch.setattr(settings, "POST_RATE_LIMIT", "2/hour")
    codes = [(await w.rep.post("/api/announcements", json=note("class", w.ids.k201))).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


# ---------- content rules ----------

async def test_results_notices_must_link_to_the_portal_and_carry_no_scores(w, monkeypatch):
    base = note("class", w.ids.k201, category="results", title="CSC 201 results", body="Results are out.")
    r = await w.lect.post("/api/announcements", json=base)
    assert r.status_code == 422 and "portal" in r.json()["detail"]
    ok = await w.lect.post("/api/announcements", json={**base, "link_url": "https://portal.example.edu/results"})
    assert ok.status_code == 200
    scores = "Ada Obi 78\nTunde Bello 64\nChika Eze 55\nMary John 41"
    r = await w.lect.post("/api/announcements", json={**base, "body": scores, "link_url": "https://portal.example.edu/results"})
    assert r.status_code == 422 and "individual scores" in r.json()["detail"]
    r = await w.lect.post("/api/announcements", json={**base, "body": "x" * 600, "link_url": "https://portal.example.edu/results"})
    assert r.status_code == 422
    monkeypatch.setattr(settings, "RESULTS_PORTAL_HOSTS", "portal.example.edu")
    assert (await w.lect.post("/api/announcements", json={**base, "link_url": "https://portal.example.edu/r"})).status_code == 200
    assert (await w.lect.post("/api/announcements", json={**base, "link_url": "https://sub.portal.example.edu/r"})).status_code == 200
    assert (await w.lect.post("/api/announcements", json={**base, "link_url": "https://evil.example.com/r"})).status_code == 422
    assert (await w.lect.post("/api/announcements", json={**base, "link_url": "https://portal.example.edu.evil.com/"})).status_code == 422


async def test_ca_dates_may_carry_a_table_of_dates(w):
    body = "CA 1: 12 Jan\nCA 2: 2 Feb\nCA 3: 23 Feb\nVenue: LT1 at 10"
    r = await w.lect.post("/api/announcements", json=note("class", w.ids.k201, category="ca", body=body))
    assert r.status_code == 200


@pytest.mark.parametrize("url", ["http://example.com/x", "javascript:alert(1)", "ftp://example.com", "https://user:pw@example.com/", "example.com"])
async def test_links_must_be_plain_https(w, url):
    r = await w.lect.post("/api/announcements", json=note("class", w.ids.k201, link_url=url))
    assert r.status_code == 422


async def test_text_is_cleaned_and_stored_as_plain_text(w):
    r = await w.lect.post(
        "/api/announcements",
        json=note("class", w.ids.k201, title="  Lab \x00 moved   to\nRoom 4 ", body="Hello\x07 <script>alert(1)</script>\r\nBring ID"),
    )
    assert r.status_code == 200
    got = r.json()
    assert got["title"] == "Lab moved to Room 4"
    assert "\x07" not in got["body"] and "\r" not in got["body"]
    assert "<script>" in got["body"]  # kept as text; the page shows it as text and never as markup


async def test_bad_input_is_rejected(w):
    assert (await w.lect.post("/api/announcements", json=note("class", w.ids.k201, title="Hi"))).status_code == 422
    assert (await w.lect.post("/api/announcements", json=note("class", w.ids.k201, category="gossip"))).status_code == 422
    assert (await w.lect.post("/api/announcements", json=note("class", w.ids.k201, level="900"))).status_code == 422
    assert (await w.lect.post("/api/announcements", json=note("galaxy", w.ids.k201))).status_code == 422
    assert (await w.lect.post("/api/announcements", json=note("class", None))).status_code == 422
    assert (await w.lect.post("/api/announcements", json=note("class", w.ids.k201, expires_at="2020-01-01T00:00:00+00:00"))).status_code == 422
    assert (await w.lect.post("/api/announcements", json=note("class", w.ids.k201, expires_at="2099-01-01T00:00:00"))).status_code == 422


async def test_posting_needs_the_client_header_and_a_session(w, client):
    r = await w.lect.post("/api/announcements", json=note("class", w.ids.k201), headers={"X-Bowen-Client": ""})
    assert r.status_code == 403
    assert (await client.post("/api/announcements", json=note("class", w.ids.k201))).status_code == 401
    assert (await client.get("/api/announcements")).status_code == 401


# ---------- reach ----------

async def test_preview_reports_reach_and_sends_nothing(w):
    r = await w.hod.post("/api/announcements/preview", json={"scope_type": "department", "scope_id": w.ids.cs})
    assert r.json()["reach"] == 2 and r.json()["sender"] == "Department officer, Computer Science"
    assert await get_pool().fetchval("SELECT count(*) FROM announcements") == 0
    r = await w.admin.post("/api/announcements/preview", json={"scope_type": "university"})
    assert r.json()["reach"] >= 9


async def test_empty_audiences_are_refused(w):
    r = await w.lect.post("/api/announcements", json=note("class", w.ids.k201, level="400"))
    assert r.status_code == 422 and r.json()["reach"] == 0


async def test_big_sends_must_be_confirmed_with_the_exact_number(w, monkeypatch):
    monkeypatch.setattr(settings, "CONFIRM_REACH_OVER", 3)
    r = await w.admin.post("/api/announcements", json=note("university"))
    assert r.status_code == 409
    reach = r.json()["reach"]
    assert reach > 3
    assert (await w.admin.post("/api/announcements", json=note("university", confirm_reach=1))).status_code == 409
    assert (await w.admin.post("/api/announcements", json=note("university", confirm_reach=reach))).status_code == 200
    assert await get_pool().fetchval("SELECT count(*) FROM announcements") == 1


# ---------- the feed ----------

async def titles(c, **params):
    return [a["title"] for a in (await c.get("/api/announcements", params=params)).json()["announcements"]]


async def test_everyone_sees_exactly_what_is_meant_for_them(w):
    async def send(client, scope, key, title, **extra):
        sid = getattr(w.ids, key) if key else None
        r = await client.post("/api/announcements", json={**note(scope, sid, **extra), "title": title})
        assert r.status_code == 200, r.text

    await send(w.reg, "university", None, "Everyone")
    await send(w.dean, "college", "coccs", "Computing college")
    await send(w.law_dean, "college", "colaw", "Law college")
    await send(w.hod, "department", "cs", "CS department")
    await send(w.lect, "course", "csc201", "CSC 201 course")
    await send(w.rep, "class", "k201", "CSC 201 class")
    await send(w.admin, "class", "k205", "CSC 205 class")
    assert await titles(w.s1) == ["CSC 201 class", "CSC 201 course", "CS department", "Computing college", "Everyone"]
    assert await titles(w.s3) == ["CSC 205 class", "CS department", "Computing college", "Everyone"]
    assert await titles(w.s2) == ["Law college", "Everyone"]
    assert await titles(w.nobody) == ["Everyone"]


async def test_level_filter_limits_who_sees_a_post(w):
    r = await w.hod.post("/api/announcements", json=note("department", w.ids.cs, level="200", title="For 200 level"))
    assert r.status_code == 200
    assert await titles(w.s1) == ["For 200 level"]
    assert await titles(w.s3) == []  # same department, level 300
    # nobody in the department is at 100 level, so that post is refused rather than sent into the void
    assert (await w.hod.post("/api/announcements", json=note("department", w.ids.cs, level="100"))).status_code == 422


async def test_feed_filters_and_pages(w):
    for i in range(3):
        await w.lect.post("/api/announcements", json={**note("class", w.ids.k201), "title": f"Course note {i}"})
    await w.reg.post("/api/announcements", json={**note("university"), "title": "Campus note"})
    assert await titles(w.s1, scope_type="university") == ["Campus note"]
    feed = (await w.s1.get("/api/announcements", params={"limit": 2})).json()["announcements"]
    assert len(feed) == 2
    older = (await w.s1.get("/api/announcements", params={"before": feed[-1]["created_at"], "limit": 10})).json()["announcements"]
    assert [a["title"] for a in older] == ["Course note 1", "Course note 0"]


async def test_expired_notices_drop_out_of_the_feed(w):
    r = await w.lect.post("/api/announcements", json=note("class", w.ids.k201, expires_at="2099-01-01T00:00:00+00:00"))
    assert r.status_code == 200
    await get_pool().execute("UPDATE announcements SET expires_at = now() - interval '1 minute'")
    assert await titles(w.s1) == []
    assert (await w.s1.get("/api/announcements/unread-count")).json()["unread"] == 0


# ---------- read receipts ----------

async def test_read_receipts_and_counts(w):
    ids = []
    for i in range(2):
        r = await w.lect.post("/api/announcements", json={**note("class", w.ids.k201), "title": f"Note {i}"})
        ids.append(r.json()["id"])
    assert (await w.s1.get("/api/announcements/unread-count")).json()["unread"] == 2
    feed = (await w.s1.get("/api/announcements")).json()
    assert feed["unread"] == 2 and all(a["read"] is False for a in feed["announcements"])
    assert (await w.s1.post(f"/api/announcements/{ids[0]}/read")).status_code == 200
    assert (await w.s1.post(f"/api/announcements/{ids[0]}/read")).status_code == 200  # idempotent
    assert (await w.s1.get("/api/announcements/unread-count")).json()["unread"] == 1
    stats = (await w.lect.get(f"/api/announcements/{ids[0]}/stats")).json()
    assert stats["audience_at_posting"] == 1 and stats["read"] == 1 and stats["not_yet_seen"] == 0
    sent = (await w.lect.get("/api/announcements/sent")).json()["announcements"]
    assert {a["id"] for a in sent} == set(ids) and all("stats" in a for a in sent)
    assert (await w.s1.post("/api/announcements/read-all")).json()["marked"] == 1
    assert (await w.s1.get("/api/announcements/unread-count")).json()["unread"] == 0


async def test_you_cannot_mark_or_inspect_what_you_cannot_see(w):
    nid = (await w.lect.post("/api/announcements", json=note("class", w.ids.k201))).json()["id"]
    assert (await w.s2.post(f"/api/announcements/{nid}/read")).status_code == 404
    assert (await w.s1.get(f"/api/announcements/{nid}/stats")).status_code == 404  # readers do not see sender statistics
    assert (await w.s2.get(f"/api/announcements/{nid}/stats")).status_code == 404
    assert (await w.hod.get(f"/api/announcements/{nid}/stats")).status_code == 200
    assert (await w.law_dean.get(f"/api/announcements/{nid}/stats")).status_code == 404


# ---------- retract and report ----------

async def test_retracting(w):
    nid = (await w.rep.post("/api/announcements", json=note("class", w.ids.k201, body="Lecture is cancelled."))).json()["id"]
    assert (await w.s2.post(f"/api/announcements/{nid}/retract", json={"reason": "sent in error"})).status_code == 404
    assert (await w.s1.post(f"/api/announcements/{nid}/retract", json={"reason": "sent in error"})).status_code == 404
    assert (await w.s1.post(f"/api/announcements/{nid}/read")).status_code == 200
    r = await w.lect.post(f"/api/announcements/{nid}/retract", json={"reason": "Wrong day, sorry."})  # a lecturer can take down a class rep's post
    assert r.status_code == 200
    feed = (await w.s1.get("/api/announcements")).json()["announcements"]  # s1 had read it, so sees that it was withdrawn
    assert feed[0]["status"] == "retracted" and feed[0]["body"] == "" and feed[0]["retract_reason"] == "Wrong day, sorry."
    assert (await w.s1.get("/api/announcements/unread-count")).json()["unread"] == 0


async def test_unread_retracted_posts_vanish_completely(w):
    nid = (await w.rep.post("/api/announcements", json=note("class", w.ids.k201))).json()["id"]
    assert (await w.rep.post(f"/api/announcements/{nid}/retract", json={"reason": "typo"})).status_code == 200
    assert await titles(w.s1) == []
    assert (await w.s1.post(f"/api/announcements/{nid}/read")).status_code == 404


async def test_a_class_rep_cannot_retract_a_lecturers_post(w):
    nid = (await w.lect.post("/api/announcements", json=note("class", w.ids.k201))).json()["id"]
    assert (await w.rep.post(f"/api/announcements/{nid}/retract", json={"reason": "I do not like it"})).status_code == 404
    assert (await w.law_dean.post(f"/api/announcements/{nid}/retract", json={"reason": "not mine to retract"})).status_code == 404
    assert (await w.admin.post(f"/api/announcements/{nid}/retract", json={"reason": "admin takedown"})).status_code == 200


async def test_reports_reach_admins(w):
    nid = (await w.rep.post("/api/announcements", json=note("class", w.ids.k201, title="Pay me money"))).json()["id"]
    assert (await w.s2.post(f"/api/announcements/{nid}/report", json={"reason": "scam"})).status_code == 404
    assert (await w.s1.post(f"/api/announcements/{nid}/report", json={"reason": "Asks for money"})).status_code == 200
    assert (await w.s1.post(f"/api/announcements/{nid}/report", json={"reason": "Asks for money again"})).status_code == 200  # no double count
    assert (await w.lect.get("/api/announcements/reports")).status_code == 403
    got = (await w.admin.get("/api/announcements/reports")).json()["reports"]
    assert len(got) == 1 and got[0]["title"] == "Pay me money" and got[0]["reports"] == 1
    assert (await w.lect.get(f"/api/announcements/{nid}/stats")).json()["reports"] == 1


async def test_everything_important_is_in_the_audit_log(w):
    nid = (await w.rep.post("/api/announcements", json=note("class", w.ids.k201))).json()["id"]
    await w.rep.post(f"/api/announcements/{nid}/retract", json={"reason": "typo"})
    claim = (await w.nobody.post("/api/roles/claims", json={"role": "lecturer", "scope_id": w.ids.csc205})).json()["id"]
    await w.dean.post(f"/api/roles/{claim}/approve")
    actions = {r["action"] for r in await get_pool().fetch("SELECT action FROM audit_log")}
    assert {"announcement.post", "announcement.retract", "role.claim", "role.approve", "org.create", "class.create"} <= actions


# ---------- classes ----------

async def test_joining_a_class_needs_the_code(w):
    assert (await w.nobody.post("/api/classes/join", json={"code": "WRONGCODE"})).status_code == 404
    sloppy = " " + w.ids.k201_code.lower()[:4] + "-" + w.ids.k201_code.lower()[4:] + " "
    r = await w.nobody.post("/api/classes/join", json={"code": sloppy})
    assert r.status_code == 200 and r.json()["code"] == "CSC 201"
    assert [c["code"] for c in (await w.nobody.get("/api/classes/mine")).json()["classes"]] == ["CSC 201"]
    assert await titles(w.nobody) == []
    assert (await w.lect.post("/api/announcements", json=note("class", w.ids.k201))).status_code == 200
    assert len(await titles(w.nobody)) == 1
    assert (await w.nobody.delete(f"/api/classes/{w.ids.k201}/membership")).status_code == 200
    assert await titles(w.nobody) == []


async def test_who_can_open_classes_and_see_codes(w):
    new = {"course_id": w.ids.csc205, "session": "2027/2028"}
    assert (await w.s1.post("/api/classes", json=new)).status_code == 403
    assert (await w.rep.post("/api/classes", json=new)).status_code == 403
    assert (await w.lect.post("/api/classes", json=new)).status_code == 403  # lectures CSC 201, not CSC 205
    assert (await w.hod.post("/api/classes", json=new)).status_code == 200
    assert (await w.hod.post("/api/classes", json=new)).status_code == 409
    assert (await w.lect.post("/api/classes", json={"course_id": w.ids.csc201, "session": "2027/2028"})).status_code == 200
    assert (await w.lect.post("/api/classes", json={"course_id": w.ids.csc201, "session": "bad"})).status_code == 422
    mine = (await w.lect.get("/api/classes/managed")).json()["classes"]
    assert {c["code"] for c in mine} == {"CSC 201"} and all(c["join_code"] for c in mine)
    rep_sees = (await w.rep.get("/api/classes/managed")).json()["classes"]
    assert [c["id"] for c in rep_sees] == [w.ids.k201]
    assert (await w.s1.get("/api/classes/managed")).json()["classes"] == []
    assert len((await w.admin.get("/api/classes/managed")).json()["classes"]) >= 5


async def test_only_officers_add_courses(w):
    body = {"code": "csc 301", "title": "Algorithms", "department_id": w.ids.cs}
    assert (await w.lect.post("/api/courses", json=body)).status_code == 403
    assert (await w.law_dean.post("/api/courses", json=body)).status_code == 403
    r = await w.hod.post("/api/courses", json=body)
    assert r.status_code == 200 and r.json()["code"] == "CSC 301"
    assert (await w.dean.post("/api/courses", json=body)).status_code == 409
    listed = (await w.s1.get("/api/org/courses", params={"department_id": w.ids.cs})).json()["courses"]
    assert [c["code"] for c in listed] == ["CSC 201", "CSC 205", "CSC 301"]


async def test_switching_off_a_college_stops_posting_to_it(w):
    assert (await w.admin.patch(f"/api/admin/org/{w.ids.colaw}", json={"active": False})).status_code == 200
    assert (await w.law_dean.post("/api/announcements", json=note("college", w.ids.colaw))).status_code == 403
    tree = (await w.admin.get("/api/org")).json()
    assert [c["short_name"] for c in tree["colleges"]] == ["COCCS"]
