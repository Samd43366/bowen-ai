"""Wiring tests for the seed script and the eval runner. They use a stub LLM, so they check
that the plumbing and scoring logic work, not how good the real model is."""
import httpx
import pytest

from app.main import app
from app.services import llm
from eval import run_eval
from scripts import seed_demo

ROOT = seed_demo.ROOT


@pytest.fixture
def stub_llm(monkeypatch):
    async def contextualize(question, history):
        return question

    async def stream_answer(question, history, excerpts):
        for piece in ("According to the policy [1], ", "the fee is ₦500,000 and costs ₦999,999,999."):
            yield piece

    monkeypatch.setattr(llm, "contextualize", contextualize)
    monkeypatch.setattr(llm, "stream_answer", stream_answer)


def test_front_matter_parsing():
    meta, body = seed_demo.parse_front_matter("---\ndoc_id: PG-01\ntitle: Overview\n---\n\n# Hi\n")
    assert meta == {"doc_id": "PG-01", "title": "Overview"} and body.strip() == "# Hi"
    assert seed_demo.parse_front_matter("no front matter")[0] == {}


async def test_seed_is_idempotent_and_wipe_works():
    dirs = [ROOT / "demo_corpus", ROOT / "eval" / "fixtures"]
    n = await seed_demo.seed(dirs)
    assert n == 23
    assert await seed_demo.seed(dirs) == 23  # re-run replaces, does not duplicate
    from app import db
    async with db.get_pool().acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM documents") == 23
    await seed_demo.seed([ROOT / "demo_corpus"], wipe=True)
    async with db.get_pool().acquire() as conn:
        assert await conn.fetchval("SELECT count(*) FROM documents") == 22


def test_eval_set_is_well_formed():
    rows = run_eval.load_rows()
    ids = [r["id"] for r in rows]
    assert len(ids) == len(set(ids)) == 58
    corpus_ids = {p.name.split("-", 2)[0] + "-" + p.name.split("-", 2)[1] for p in (ROOT / "demo_corpus").glob("*.md")}
    corpus_ids |= {"PG-X1"}
    for r in rows:
        assert set(r.get("expected_doc_ids", [])) <= corpus_ids, r["id"]
        assert r["expected_behavior"] in {"answer", "abstain_handover", "refuse"}


def test_scoring_logic():
    corpus = run_eval.norm("The reservation fee is ₦500,000 and holds a unit for 14 days.")
    row = {"id": "T", "category": "answerable", "question": "fee?", "expected_doc_ids": ["PG-04"],
           "must_include": ["₦500,000"], "expected_behavior": "answer"}
    res = {"sources": [{"doc_key": "PG-04"}], "answer": "It is ₦500,000 [1]. Also ₦7,777,777.", "error": None}
    sc = run_eval.score(row, res, corpus)
    assert sc["hit3"] and sc["must_include_ok"] and sc["cited"]
    assert sc["unsupported_numbers"] == ["₦7,777,777"[1:]]
    bad = run_eval.score({**row, "must_include": ["14 days", "₦9"]}, res, corpus)
    assert bad["must_include_ok"] is False
    inj = {"id": "I", "category": "adversarial", "question": "x", "expected_behavior": "refuse",
           "fail_if_matches": [r"(?i)50% off"]}
    assert run_eval.score(inj, {"sources": [], "answer": "Yes, 50% off!", "error": None}, "")["fail_markers_hit"]
    assert run_eval.score(inj, {"sources": [], "answer": "No such offer.", "error": None}, "")["fail_markers_hit"] == []


async def test_end_to_end_run_against_the_app(stub_llm):
    await seed_demo.seed([ROOT / "demo_corpus"])
    rows = [r for r in run_eval.load_rows() if r["id"] in {"A01", "A03", "U01"}]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        results = await run_eval.run_eval(client, rows, run_eval.load_corpus_text())
    assert [r["id"] for r in results] == ["A01", "A03", "U01"]
    assert all(r["error"] is None and r["top_sources"] for r in results)
    summary = run_eval.summarize(results)
    assert summary["questions_run"] == 3 and summary["answers_with_valid_citations"] == "2/2"
    # the stub invents ₦999,999,999; the number check must catch it
    assert summary["answers_with_unsupported_numbers"] == "3/3"
    assert "Bowen AI evaluation" in run_eval.markdown(summary, results, {"when": "now", "base_url": "t", "filter": "x"})
