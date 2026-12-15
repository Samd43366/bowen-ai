import pytest

from app.config import settings
from app.db import get_pool
from tests.conftest import sign_up
from tests.test_chat import events, fake_llm  # noqa: F401  (fixture reuse)


@pytest.fixture
async def admin(client, outbox, monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_EMAILS", "boss@example.com")
    await sign_up(client, outbox, email="boss@example.com", name="The Boss")
    return client


async def test_admin_routes_reject_anonymous_and_students(client, outbox):
    for path in ("/api/admin/overview", "/api/admin/documents", "/api/admin/users", "/api/admin/unanswered"):
        assert (await client.get(path)).status_code == 401
    await sign_up(client, outbox)
    for path in ("/api/admin/overview", "/api/admin/documents", "/api/admin/users", "/api/admin/unanswered",
                 "/api/admin/feedback", "/api/admin/audit"):
        assert (await client.get(path)).status_code == 403
    r = await client.post("/api/admin/documents", files={"file": ("a.txt", b"hello world")})
    assert r.status_code == 403


async def test_upload_processes_in_background_and_becomes_searchable(admin, fake_llm):
    r = await admin.post(
        "/api/admin/documents",
        files={"file": ("fees.md", b"## Hostel fees\n\nThe hostel fee is 150000 naira per session.")},
        data={"title": "Fees schedule", "category": "Finance", "allow_download": "true"},
    )
    assert r.status_code == 202, r.text
    doc = r.json()["document"]
    assert doc["title"] == "Fees schedule" and doc["allow_download"] is True
    listed = (await admin.get("/api/admin/documents")).json()["documents"]
    assert listed[0]["status"] == "ready" and listed[0]["n_chunks"] >= 1
    ev = events(await admin.post("/api/ask", json={"question": "hostel fee"}))
    sources = next(e for e in ev if e["type"] == "sources")["data"]
    assert sources[0]["title"] == "Fees schedule" and sources[0]["allow_download"] is True
    assert (await admin.get(f"/api/documents/{doc['id']}/file")).status_code == 200


async def test_bad_uploads_are_refused(admin, monkeypatch):
    assert (await admin.post("/api/admin/documents", files={"file": ("virus.exe", b"MZ....")})).status_code == 415
    assert (await admin.post("/api/admin/documents", files={"file": ("empty.txt", b"")})).status_code == 422
    monkeypatch.setattr(settings, "MAX_UPLOAD_BYTES", 10)
    assert (await admin.post("/api/admin/documents", files={"file": ("big.txt", b"x" * 50)})).status_code == 413


async def test_unreadable_upload_shows_as_failed_with_reason(admin):
    await admin.post("/api/admin/documents", files={"file": ("scan.pdf", b"not really a pdf")})
    doc = (await admin.get("/api/admin/documents")).json()["documents"][0]
    assert doc["status"] == "failed" and doc["error"]


async def test_replace_swaps_the_content(admin, fake_llm):
    r = await admin.post("/api/admin/documents", files={"file": ("a.md", b"## Fees\n\nThe fee is 100 naira.")})
    doc_id = r.json()["document"]["id"]
    r = await admin.put(f"/api/admin/documents/{doc_id}", files={"file": ("a.md", b"## Fees\n\nThe fee is 999 naira.")})
    assert r.status_code == 202
    texts = [x["content"] for x in await get_pool().fetch("SELECT content FROM chunks")]
    assert any("999" in t for t in texts) and not any("100 naira" in t for t in texts)
    assert (await admin.put("/api/admin/documents/00000000-0000-0000-0000-000000000000",
                            files={"file": ("a.md", b"x y z")})).status_code == 404


async def test_edit_download_flag_and_delete_cascades_chunks(admin):
    r = await admin.post("/api/admin/documents", files={"file": ("a.md", b"## Fees\n\nThe fee is 100 naira.")})
    doc_id = r.json()["document"]["id"]
    assert (await admin.get(f"/api/documents/{doc_id}/file")).status_code == 200  # admin may always fetch
    assert (await admin.patch(f"/api/admin/documents/{doc_id}", json={"allow_download": True, "title": "New"})).json()["document"]["allow_download"] is True
    assert (await admin.delete(f"/api/admin/documents/{doc_id}")).status_code == 200
    assert await get_pool().fetchval("SELECT count(*) FROM chunks") == 0
    assert await get_pool().fetchval("SELECT count(*) FROM document_files") == 0
    assert (await admin.delete(f"/api/admin/documents/{doc_id}")).status_code == 404


async def test_last_admin_cannot_be_demoted_or_disabled(admin, make_client, outbox):
    me = (await admin.get("/api/auth/me")).json()["user"]
    assert (await admin.patch(f"/api/admin/users/{me['id']}", json={"role": "student"})).status_code == 409
    assert (await admin.patch(f"/api/admin/users/{me['id']}", json={"disabled": True})).status_code == 409

    other = make_client()
    second = await sign_up(other, outbox, email="bola@example.com", name="Bola Ade")
    assert (await admin.patch(f"/api/admin/users/{second['id']}", json={"role": "admin"})).status_code == 200
    assert (await admin.patch(f"/api/admin/users/{me['id']}", json={"role": "staff"})).status_code == 200


async def test_disabling_a_user_ends_their_sessions(admin, make_client, outbox):
    other = make_client()
    user = await sign_up(other, outbox, email="bola@example.com", name="Bola Ade")
    assert (await admin.patch(f"/api/admin/users/{user['id']}", json={"disabled": True})).status_code == 200
    assert (await other.get("/api/auth/me")).json()["user"] is None
    r = await other.post("/api/auth/login", json={"email": "bola@example.com", "password": "correct horse battery"})
    assert r.status_code == 403


async def test_users_list_never_exposes_secrets(admin):
    body = (await admin.get("/api/admin/users")).text
    assert "password" not in body and "argon2" not in body


async def test_unanswered_questions_flow_and_overview(admin, fake_llm):
    await admin.post("/api/ask", json={"question": "When is convocation?"})  # nothing indexed -> unanswered
    q = (await admin.get("/api/admin/unanswered")).json()["questions"]
    assert [x["question"] for x in q] == ["When is convocation?"]
    ov = (await admin.get("/api/admin/overview")).json()
    assert ov["open_unanswered"] == 1 and ov["questions_7d"] == 1 and ov["users"] == 1
    assert (await admin.post(f"/api/admin/unanswered/{q[0]['id']}/resolve")).status_code == 200
    assert (await admin.post(f"/api/admin/unanswered/{q[0]['id']}/resolve")).status_code == 404
    assert (await admin.get("/api/admin/unanswered")).json()["questions"] == []
    assert len((await admin.get("/api/admin/unanswered?status=resolved")).json()["questions"]) == 1


async def test_wrong_answer_feedback_reaches_admins_with_question(admin, fake_llm):
    await admin.post("/api/admin/documents", files={"file": ("a.md", b"## Fees\n\nThe hostel fee is 150000 naira.")})
    cid = events(await admin.post("/api/ask", json={"question": "hostel fee"}))[0]["id"]
    mid = (await admin.get(f"/api/conversations/{cid}")).json()["messages"][1]["id"]
    await admin.post(f"/api/messages/{mid}/feedback", json={"kind": "wrong", "note": "outdated"})
    item = (await admin.get("/api/admin/feedback")).json()["feedback"][0]
    assert item["question"] == "hostel fee" and item["note"] == "outdated" and "150000" in item["answer"]


async def test_actions_are_written_to_the_activity_log(admin):
    await admin.post("/api/admin/documents", files={"file": ("a.md", b"## Fees\n\nThe fee is 100 naira.")})
    events_ = (await admin.get("/api/admin/audit")).json()["events"]
    assert events_[0]["action"] == "document.upload" and events_[0]["actor"] == "boss@example.com"


async def test_admin_writes_need_the_client_header(admin):
    r = await admin.post("/api/admin/documents", files={"file": ("a.md", b"## x\n\nhello there")}, headers={"X-Bowen-Client": ""})
    assert r.status_code == 403
