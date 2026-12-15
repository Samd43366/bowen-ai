"""The shipped sample handbook loads and the right document comes back for typical questions.
Uses the offline fake embeddings, so this exercises the lexical half of hybrid search and the plumbing."""
from pathlib import Path

import pytest

from app.db import get_pool
from app.services.retrieval import retrieve
from scripts.seed_demo import seed

CASES = [
    ("How much is the hostel fee for a single room?", "Hostel and Accommodation Guide"),
    ("What time does the library open on Saturday?", "Library Services"),
    ("How do I petition for remarking of my script?", "Examinations and Results"),
    ("What CGPA puts a student on academic probation?", "Student Handbook"),
    ("Can I pay tuition in instalments?", "Fees and Payments"),
    ("How long does a transcript request take?", "Student Support and Contacts"),
]


@pytest.fixture
async def loaded():
    root = Path(__file__).resolve().parent.parent / "sample_docs"
    assert await seed(root) == 6
    ready = await get_pool().fetchval("SELECT count(*) FROM documents WHERE status = 'ready'")
    assert ready == 6


@pytest.mark.parametrize("question,expected", CASES)
async def test_expected_document_is_in_the_top_results(loaded, question, expected):
    titles = [c["title"] for c in await retrieve(question, 3)]
    assert expected in titles, titles
