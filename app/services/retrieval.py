"""Hybrid retrieval in one SQL statement: dense (pgvector, cosine) and lexical (Postgres
full text) candidates, fused with reciprocal rank fusion. Only documents whose status is
'ready' are searched."""

import re

from app import db
from app.config import settings
from app.db import get_pool
from app.services.embeddings import embed_query, to_pg

_RRF_K = 60
_WORDS = re.compile(r"[A-Za-z0-9]{2,}")

_SQL = """
WITH dense AS (
    SELECT c.id, row_number() OVER (ORDER BY c.embedding <=> $1::vector) AS r
    FROM chunks c JOIN documents d ON d.id = c.document_id AND d.status = 'ready'
    ORDER BY c.embedding <=> $1::vector
    LIMIT $2
), lexical AS (
    SELECT c.id, row_number() OVER (ORDER BY ts_rank_cd(c.tsv, q.query) DESC) AS r
    FROM chunks c JOIN documents d ON d.id = c.document_id AND d.status = 'ready',
         to_tsquery('english', $3) AS q(query)
    WHERE c.tsv @@ q.query
    ORDER BY ts_rank_cd(c.tsv, q.query) DESC
    LIMIT $2
), fused AS (
    SELECT id, sum(1.0 / ($5 + r)) AS score
    FROM (SELECT id, r FROM dense UNION ALL SELECT id, r FROM lexical) u
    GROUP BY id
)
SELECT c.id, c.chunk_index, c.heading, c.content, d.id AS document_id, d.title, d.category, d.allow_download, d.updated_at,
       f.score, 1 - (c.embedding <=> $1::vector) AS cosine
FROM fused f
JOIN chunks c ON c.id = f.id
JOIN documents d ON d.id = c.document_id
ORDER BY f.score DESC, c.id
LIMIT $4
"""


def lexical_query(question: str) -> str:
    """OR together the alphanumeric words of the question. Natural-language questions rarely
    contain only words that all appear in one chunk, so AND matching finds nothing."""
    words = sorted({w.lower() for w in _WORDS.findall(question)})[:24]
    return " | ".join(words)


async def retrieve(question: str, k: int | None = None) -> list[dict]:
    k = k or settings.TOP_K
    vector = to_pg(await embed_query(question))
    candidates = max(20, k * 4)
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            await conn.execute("SET LOCAL hnsw.ef_search = 100")
            if db.SUPPORTS_ITERATIVE_SCAN:
                # The status join filters rows after the index scan; keep scanning until enough pass.
                await conn.execute("SET LOCAL hnsw.iterative_scan = 'relaxed_order'")
            rows = await conn.fetch(_SQL, vector, candidates, lexical_query(question), k, _RRF_K)
    results = [dict(r) for r in rows]
    if settings.MIN_DENSE_SIMILARITY > 0:
        results = [r for r in results if r["cosine"] >= settings.MIN_DENSE_SIMILARITY]
    return results
