import json
from pathlib import Path

import asyncpg
import pytest

from app import db
from app.config import settings
from app.services import sessions
from app.services.embeddings import embed_documents, to_pg
from app.services.ingest import IngestError, ingest
from app.services.retrieval import delete_document, lexical_query, list_documents, retrieve
from app.services.sessions import DEMO_OWNER

ROOT = Path(__file__).resolve().parent.parent


async def add(owner, title, text, key=None, **kw):
    return await ingest(owner=owner, title=title, doc_key=key or title, text=text, **kw)


def test_lexical_query_ors_alphanumeric_words_only():
    q = lexical_query("What's the fee? '; DROP TABLE x; --")
    assert " | " in q and ";" not in q and "'" not in q and "drop" in q


async def test_demo_documents_are_visible_to_everyone():
    await add(DEMO_OWNER, "Refund policy", "## Refunds\n\nRefunds are paid within 21 working days.")
    token, _ = await sessions.create_session()
    owner = await sessions.resolve(token)
    for who in (DEMO_OWNER, owner):
        hits = await retrieve("how long do refunds take", who)
        assert hits and hits[0]["title"] == "Refund policy"


async def test_one_visitors_upload_is_invisible_to_others_and_to_anonymous_callers():
    t1, _ = await sessions.create_session()
    t2, _ = await sessions.create_session()
    a, b = await sessions.resolve(t1), await sessions.resolve(t2)
    await add(a, "A private note", "## Note\n\nThe vault code word is zebra-umbrella-42.")

    assert any("zebra" in h["content"] for h in await retrieve("vault code word", a))
    assert not any("zebra" in h["content"] for h in await retrieve("vault code word", b))
    assert not any("zebra" in h["content"] for h in await retrieve("vault code word", DEMO_OWNER))
    assert [d["title"] for d in await list_documents(b)] == []


async def test_a_visitor_cannot_delete_someone_elses_or_demo_documents():
    t1, _ = await sessions.create_session()
    t2, _ = await sessions.create_session()
    a, b = await sessions.resolve(t1), await sessions.resolve(t2)
    mine = await add(a, "Mine", "## S\n\nsome text here")
    demo = await add(DEMO_OWNER, "Shared", "## S\n\nshared text here")

    assert await delete_document(b, mine["id"]) is False
    assert await delete_document(a, demo["id"]) is False
    assert await delete_document(DEMO_OWNER, demo["id"]) is False
    assert await delete_document(a, mine["id"]) is True
    assert await db.get_pool().fetchval("SELECT count(*) FROM chunks WHERE document_id = $1::uuid", mine["id"]) == 0


async def test_database_rejects_a_chunk_whose_owner_differs_from_its_document():
    doc = await add(DEMO_OWNER, "Shared", "## S\n\nshared text here")
    [vec] = await embed_documents(["x"])
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        await db.get_pool().execute(
            "INSERT INTO chunks (document_id, owner, chunk_index, content, embedding) VALUES ($1::uuid, 'someone', 0, 'x', $2::vector)",
            doc["id"], to_pg(vec),
        )


async def test_duplicate_upload_is_rejected():
    t, _ = await sessions.create_session()
    owner = await sessions.resolve(t)
    await add(owner, "Same", "## S\n\nidentical content", key="U-abc")
    with pytest.raises(IngestError) as exc:
        await add(owner, "Same again", "## S\n\nidentical content", key="U-abc")
    assert exc.value.status == 409


async def test_document_count_quota(monkeypatch):
    monkeypatch.setattr(settings, "MAX_DOCS_PER_SESSION", 2)
    t, _ = await sessions.create_session()
    owner = await sessions.resolve(t)
    await add(owner, "one", "## S\n\ntext one")
    await add(owner, "two", "## S\n\ntext two")
    with pytest.raises(IngestError) as exc:
        await add(owner, "three", "## S\n\ntext three")
    assert exc.value.status == 409


async def test_chunk_quotas(monkeypatch):
    long_text = "## S\n\n" + " ".join(f"Sentence {i} is here." for i in range(300))
    t, _ = await sessions.create_session()
    owner = await sessions.resolve(t)

    monkeypatch.setattr(settings, "MAX_CHUNKS_PER_DOC", 3)
    with pytest.raises(IngestError) as exc:
        await add(owner, "big", long_text)
    assert exc.value.status == 413

    monkeypatch.setattr(settings, "MAX_CHUNKS_PER_DOC", 300)
    monkeypatch.setattr(settings, "MAX_CHUNKS_PER_SESSION", 3)
    with pytest.raises(IngestError) as exc:
        await add(owner, "big", long_text)
    assert exc.value.status == 413

    monkeypatch.setattr(settings, "MAX_CHUNKS_PER_SESSION", 800)
    monkeypatch.setattr(settings, "MAX_TOTAL_UPLOAD_CHUNKS", 3)
    with pytest.raises(IngestError) as exc:
        await add(owner, "big", long_text)
    assert exc.value.status == 503


async def test_reseeding_a_demo_document_replaces_it():
    await add(DEMO_OWNER, "Policy", "## S\n\nold wording", key="P-1", replace=True)
    await add(DEMO_OWNER, "Policy", "## S\n\nnew wording", key="P-1", replace=True)
    docs = await list_documents(DEMO_OWNER)
    assert len(docs) == 1
    hits = await retrieve("wording", DEMO_OWNER)
    assert any("new wording" in h["content"] for h in hits) and not any("old wording" in h["content"] for h in hits)


async def test_expired_sessions_and_their_data_are_purged():
    t_live, _ = await sessions.create_session()
    t_dead, _ = await sessions.create_session()
    live, dead = await sessions.resolve(t_live), await sessions.resolve(t_dead)
    await add(live, "keep", "## S\n\nkeep this")
    await add(dead, "drop", "## S\n\ndrop this")
    await add(DEMO_OWNER, "demo", "## S\n\ndemo stays")
    await db.get_pool().execute("UPDATE sessions SET expires_at = now() - interval '1 minute' WHERE id = $1", dead)

    assert await sessions.resolve(t_dead) is None
    removed = await sessions.purge_expired()
    assert removed == 1
    titles = {r["title"] for r in await db.get_pool().fetch("SELECT title FROM documents")}
    assert titles == {"keep", "demo"}
    assert await db.get_pool().fetchval("SELECT count(*) FROM chunks WHERE owner = $1", dead) == 0


async def test_session_token_is_stored_only_as_a_hash():
    token, _ = await sessions.create_session()
    stored = await db.get_pool().fetchval("SELECT id FROM sessions")
    assert stored != token and token not in stored and len(stored) == 64


async def test_empty_library_returns_nothing_instead_of_failing():
    assert await retrieve("anything at all", DEMO_OWNER) == []


async def test_stopword_only_question_does_not_error():
    await add(DEMO_OWNER, "Doc", "## S\n\nsome text")
    assert isinstance(await retrieve("what is the", DEMO_OWNER), list)


async def test_smoke_retrieval_over_demo_corpus_with_fake_embeddings():
    """Wiring check only. The fake embedder is lexical, so this says nothing about real
    semantic quality; measure that with eval/run_eval.py against the real embedder."""
    import re

    for path in sorted((ROOT / "demo_corpus").glob("*.md")):
        raw = path.read_text(encoding="utf-8")
        meta = dict(re.findall(r"^(\w+):\s*(.+)$", raw.split("---")[1], re.M))
        body = raw.split("---", 2)[2]
        await add(DEMO_OWNER, meta["title"], body, key=meta["doc_id"], replace=True)

    rows = [json.loads(line) for line in (ROOT / "eval" / "eval_set.jsonl").read_text().splitlines() if line.strip()]
    rows = [r for r in rows if r["category"] in ("answerable", "multi_doc")]
    hits = 0
    for r in rows:
        got = {h["doc_key"] for h in await retrieve(r["question"], DEMO_OWNER, 5)}
        hits += bool(got & set(r["expected_doc_ids"]))
    print(f"\nsmoke hit@5 (fake embeddings): {hits}/{len(rows)}")
    assert hits / len(rows) >= 0.6
