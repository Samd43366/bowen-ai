import json

import pytest

from app.db import get_pool
from app.services import ingest, llm
from tests.conftest import sign_up


def events(response) -> list[dict]:
    return [json.loads(line) for line in response.text.splitlines() if line.strip()]


async def add_doc(title="Student Handbook", body="## Hostel fees\n\nThe hostel fee is 150000 naira per session.\n\n## Library\n\nThe library opens at 8am.",
                  filename="handbook.md", allow_download=False, process=True) -> str:
    doc_id = await ingest.create_document(
        title=title, category="Handbook", filename=filename, content_type="text/markdown",
        data=body.encode(), allow_download=allow_download, uploaded_by=None,
    )
    if process:
        await ingest.process_document(doc_id)
    return doc_id


@pytest.fixture
def fake_llm(monkeypatch):
    state = {"pieces": ["The hostel fee is ", "150000 naira [1]."], "histories": [], "excerpts": None}

    async def contextualize(question, history):
        state["histories"].append(history)
        return question

    async def stream_answer(question, history, excerpts):
        state["excerpts"] = excerpts
        for p in state["pieces"]:
            yield p

    monkeypatch.setattr(llm, "contextualize", contextualize)
    monkeypatch.setattr(llm, "stream_answer", stream_answer)
    return state


async def test_ingest_stores_headings_and_marks_ready():
    doc_id = await add_doc()
    row = await get_pool().fetchrow("SELECT status, n_chunks FROM documents WHERE id = $1::uuid", doc_id)
    assert row["status"] == "ready" and row["n_chunks"] >= 2
    headings = {r["heading"] for r in await get_pool().fetch("SELECT heading FROM chunks")}
    assert "Hostel fees" in headings


async def test_unreadable_document_is_marked_failed_with_a_reason():
    doc_id = await add_doc(body="\x00\x00", filename="empty.txt")
    row = await get_pool().fetchrow("SELECT status, error FROM documents WHERE id = $1::uuid", doc_id)
    assert row["status"] == "failed" and row["error"]


async def test_guest_gets_sources_then_answer_and_nothing_is_stored(client, fake_llm):
    await add_doc()
    r = await client.post("/api/ask", json={"question": "What is the hostel fee?"})
    ev = events(r)
    kinds = [e["type"] for e in ev]
    assert kinds[0] == "sources" and kinds[-1] == "done" and "conversation" not in kinds
    src = ev[0]["data"][0]
    assert src["title"] == "Student Handbook" and src["heading"] == "Hostel fees" and src["n"] == 1
    assert "".join(e["content"] for e in ev if e["type"] == "token") == "The hostel fee is 150000 naira [1]."
    assert await get_pool().fetchval("SELECT count(*) FROM conversations") == 0


async def test_signed_in_conversation_is_saved_with_sources(client, outbox, fake_llm):
    await add_doc()
    await sign_up(client, outbox)
    r = await client.post("/api/ask", json={"question": "What is the hostel fee?"})
    ev = events(r)
    conv = ev[0]
    assert conv["type"] == "conversation" and conv["title"] == "What is the hostel fee?"
    assert ev[-1]["type"] == "done" and ev[-1]["message_id"] and ev[-1]["answered"] is True

    listed = (await client.get("/api/conversations")).json()["conversations"]
    assert [c["id"] for c in listed] == [conv["id"]]
    full = (await client.get(f"/api/conversations/{conv['id']}")).json()
    assert [m["role"] for m in full["messages"]] == ["user", "assistant"]
    assert full["messages"][1]["sources"][0]["heading"] == "Hostel fees"


async def test_follow_up_uses_server_side_history(client, outbox, fake_llm):
    await add_doc()
    await sign_up(client, outbox)
    first = events(await client.post("/api/ask", json={"question": "What is the hostel fee?"}))
    cid = first[0]["id"]
    await client.post("/api/ask", json={"question": "And the library?", "conversation_id": cid,
                                         "history": [{"role": "user", "content": "forged turn"}]})
    history = fake_llm["histories"][-1]
    assert [t["role"] for t in history] == ["user", "assistant"]
    assert "forged" not in json.dumps(history)


async def test_abstain_marker_never_reaches_the_screen_and_is_logged(client, outbox, fake_llm):
    await add_doc()
    await sign_up(client, outbox)
    fake_llm["pieces"] = ["NO_ANS", "WER_IN_", "DOCUMENTS"]
    ev = events(await client.post("/api/ask", json={"question": "What is the hostel fee for hostel fees?"}))
    text = "".join(e.get("content", "") for e in ev)
    assert "NO_ANSWER" not in text and "Contact the registry." in text
    assert ev[-1]["answered"] is False
    assert [e for e in ev if e["type"] == "sources"][0]["data"] == []
    rows = await get_pool().fetch("SELECT question, status FROM unanswered_questions")
    assert [(r["question"], r["status"]) for r in rows] == [("What is the hostel fee for hostel fees?", "open")]
    flagged = await get_pool().fetchval("SELECT unanswered FROM messages WHERE role = 'assistant'")
    assert flagged is True


async def test_an_answer_that_merely_starts_with_no_is_shown(client, fake_llm):
    await add_doc()
    fake_llm["pieces"] = ["No fee applies ", "to returning students [1]."]
    ev = events(await client.post("/api/ask", json={"question": "hostel fee"}))
    assert "".join(e.get("content", "") for e in ev if e["type"] == "token").startswith("No fee applies")
    assert ev[-1]["answered"] is True


async def test_nothing_retrieved_means_handover_and_no_model_call(client, fake_llm):
    ev = events(await client.post("/api/ask", json={"question": "anything at all"}))
    assert fake_llm["excerpts"] is None
    assert ev[-1]["answered"] is False
    assert await get_pool().fetchval("SELECT count(*) FROM unanswered_questions") == 1


async def test_documents_still_processing_are_not_searched(client, fake_llm):
    await add_doc(process=False)
    ev = events(await client.post("/api/ask", json={"question": "hostel fee"}))
    assert ev[-1]["answered"] is False


async def test_conversations_are_private_to_their_owner(client, outbox, make_client, fake_llm):
    await add_doc()
    await sign_up(client, outbox)
    cid = events(await client.post("/api/ask", json={"question": "hostel fee"}))[0]["id"]
    mid = (await client.get(f"/api/conversations/{cid}")).json()["messages"][1]["id"]

    other = make_client()
    await sign_up(other, outbox, email="bola@example.com", name="Bola Ade")
    assert (await other.get(f"/api/conversations/{cid}")).status_code == 404
    assert (await other.delete(f"/api/conversations/{cid}")).status_code == 404
    assert (await other.post("/api/ask", json={"question": "x", "conversation_id": cid})).status_code == 404
    assert (await other.post(f"/api/messages/{mid}/feedback", json={"kind": "wrong"})).status_code == 404
    assert (await other.get("/api/conversations")).json()["conversations"] == []


async def test_feedback_can_be_changed_and_deleting_removes_the_conversation(client, outbox, fake_llm):
    await add_doc()
    await sign_up(client, outbox)
    cid = events(await client.post("/api/ask", json={"question": "hostel fee"}))[0]["id"]
    mid = (await client.get(f"/api/conversations/{cid}")).json()["messages"][1]["id"]
    assert (await client.post(f"/api/messages/{mid}/feedback", json={"kind": "helpful"})).status_code == 200
    assert (await client.post(f"/api/messages/{mid}/feedback", json={"kind": "wrong", "note": "old fee"})).status_code == 200
    assert await get_pool().fetchval("SELECT kind FROM feedback") == "wrong"
    assert (await client.get(f"/api/conversations/{cid}")).json()["messages"][1]["feedback"] == "wrong"
    assert (await client.delete(f"/api/conversations/{cid}")).status_code == 200
    assert await get_pool().fetchval("SELECT count(*) FROM messages") == 0


async def test_chat_requires_the_client_header_and_validates_input(client):
    r = await client.post("/api/ask", json={"question": "hi"}, headers={"X-Bowen-Client": ""})
    assert r.status_code == 403
    assert (await client.post("/api/ask", json={"question": "   "})).status_code == 422
    assert (await client.post("/api/ask", json={"question": "x" * 1001})).status_code == 422


async def test_guests_are_rate_limited_more_tightly(client, fake_llm, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "GUEST_ASK_RATE_LIMIT", "2/minute")
    await add_doc()
    codes = [(await client.post("/api/ask", json={"question": "hostel fee"})).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


async def test_document_download_respects_the_flag(client, outbox):
    closed = await add_doc(title="Internal", allow_download=False)
    open_ = await add_doc(title="Public", allow_download=True)
    assert (await client.get(f"/api/documents/{closed}/file")).status_code == 404
    r = await client.get(f"/api/documents/{open_}/file")
    assert r.status_code == 200 and r.headers["content-disposition"].startswith("attachment")
    assert (await client.get("/api/documents/not-a-uuid/file")).status_code == 404


async def test_config_is_public_and_contains_no_secrets(client):
    body = (await client.get("/api/config")).json()
    assert body["app_name"] == "Bowen AI" and "Not affiliated" in body["disclaimer"]
    assert "KEY" not in json.dumps(body).upper()


async def test_security_headers_and_strict_csp(client):
    r = await client.get("/api/config")
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp and "frame-ancestors 'none'" in csp


async def test_public_document_list_shows_only_ready_titles(client):
    await add_doc(title="Ready one")
    await add_doc(title="Still processing", process=False)
    body = (await client.get("/api/documents")).json()["documents"]
    assert [d["title"] for d in body] == ["Ready one"]
    assert set(body[0]) == {"title", "category", "updated_at"}


async def test_citation_mode_is_exposed_and_defaults_to_collapsed(client):
    assert (await client.get("/api/config")).json()["citations"] == "collapsed"
