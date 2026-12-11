"""Hybrid retrieval in one SQL statement: dense (pgvector, cosine) and lexical (Postgres
full text) candidates, fused with reciprocal rank fusion.

Visibility is decided here, in SQL, from a trusted owner id: a caller sees the shared
'demo' library plus its own uploads and nothing else.
"""

import re

from app import db
from app.config import settings
from app.db import get_pool
from app.services.embeddings import embed_query, to_pg
from app.services.sessions import DEMO_OWNER

_RRF_K = 60
_WORDS = re.compile(r"[A-Za-z0-9]{2,}")

_SQL = """
WITH dense AS (
    SELECT c.id, row_number() OVER (ORDER BY c.embedding <=> $1::vector) AS r
    FROM chunks c
    WHERE c.owner IN ('demo', $2)
    ORDER BY c.embedding <=> $1::vector
    LIMIT $3
), lexical AS (
    SELECT c.id, row_number() OVER (ORDER BY ts_rank_cd(c.tsv, q.query) DESC) AS r
    FROM chunks c, to_tsquery('english', $4) AS q(query)
    WHERE c.owner IN ('demo', $2) AND c.tsv @@ q.query
    ORDER BY ts_rank_cd(c.tsv, q.query) DESC
    LIMIT $3
), fused AS (
    SELECT id, sum(1.0 / ($6 + r)) AS score
    FROM (SELECT id, r FROM dense UNION ALL SELECT id, r FROM lexical) u
    GROUP BY id
)
SELECT c.id, c.chunk_index, c.content, d.doc_key, d.title, f.score,
       1 - (c.embedding <=> $1::vector) AS cosine
FROM fused f
JOIN chunks c ON c.id = f.id
JOIN documents d ON d.id = c.document_id
ORDER BY f.score DESC, c.id
LIMIT $5
"""


def lexical_query(question: str) -> str:
    """OR together the alphanumeric words of the question. Natural-language questions rarely
    contain only words that all appear in one chunk, so AND matching finds nothing."""
    words = sorted({w.lower() for w in _WORDS.findall(question)})[:24]
    return " | ".join(words)


async def retrieve(question: str, owner: str, k: int | None = None) -> list[dict]:
    k = k or settings.TOP_K
    vector = to_pg(await embed_query(question))
    candidates = max(20, k * 4)
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            await conn.execute("SET LOCAL hnsw.ef_search = 100")
            if db.SUPPORTS_ITERATIVE_SCAN:
                # Keeps scanning the index until enough rows pass the owner filter.
                await conn.execute("SET LOCAL hnsw.iterative_scan = 'relaxed_order'")
            rows = await conn.fetch(_SQL, vector, owner, candidates, lexical_query(question), k, _RRF_K)
    results = [dict(r) for r in rows]
    if settings.MIN_DENSE_SIMILARITY > 0:
        results = [r for r in results if r["cosine"] >= settings.MIN_DENSE_SIMILARITY]
    return results


async def list_documents(owner: str) -> list[dict]:
    rows = await get_pool().fetch(
        """
        SELECT id, owner, doc_key, title, filename, n_chunks, created_at
        FROM documents
        WHERE owner IN ($1, $2)
        ORDER BY (owner = $1) DESC, created_at, title
        """,
        DEMO_OWNER, owner,
    )
    return [
        {
            "id": str(r["id"]),
            "scope": "demo" if r["owner"] == DEMO_OWNER else "own",
            "doc_key": r["doc_key"],
            "title": r["title"],
            "filename": r["filename"],
            "n_chunks": r["n_chunks"],
            "created_at": r["created_at"].isoformat(),
        }
        for r in rows
    ]


async def delete_document(owner: str, doc_id: str) -> bool:
    """Delete one of the caller's own documents. Demo documents can never be deleted here."""
    if owner == DEMO_OWNER:
        return False
    result = await get_pool().execute("DELETE FROM documents WHERE id = $1::uuid AND owner = $2", doc_id, owner)
    return result.endswith(" 1")
