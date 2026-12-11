import asyncpg

from app.config import settings
from app.db import get_pool
from app.services.chunking import chunk_document
from app.services.embeddings import EmbeddingError, embed_documents, to_pg
from app.services.sessions import DEMO_OWNER


class IngestError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


async def _check_quota(conn: asyncpg.Connection, owner: str, new_chunks: int) -> None:
    if owner == DEMO_OWNER:
        return
    n_docs, n_chunks = await conn.fetchrow(
        "SELECT count(*), coalesce(sum(n_chunks), 0) FROM documents WHERE owner = $1", owner
    )
    if n_docs >= settings.MAX_DOCS_PER_SESSION:
        raise IngestError(409, f"You can add up to {settings.MAX_DOCS_PER_SESSION} documents. Remove one first.")
    if n_chunks + new_chunks > settings.MAX_CHUNKS_PER_SESSION:
        raise IngestError(413, "Your uploads are at the storage limit. Remove a document first.")
    total = await conn.fetchval("SELECT coalesce(sum(n_chunks), 0) FROM documents WHERE owner <> $1", DEMO_OWNER)
    if total + new_chunks > settings.MAX_TOTAL_UPLOAD_CHUNKS:
        raise IngestError(503, "Upload storage is full right now. Try again later.")


async def ingest(
    *,
    owner: str,
    title: str,
    doc_key: str,
    text: str,
    filename: str | None = None,
    size_bytes: int | None = None,
    replace: bool = False,
) -> dict:
    """Chunk, embed and store one document under `owner`.

    `replace` is for the shared demo library: re-seeding a document with the same key
    swaps the old version out. Visitor uploads never replace.
    """
    chunks = chunk_document(title, text, settings.CHUNK_SIZE, settings.CHUNK_OVERLAP)
    if not chunks:
        raise IngestError(422, "No readable text found in this file.")
    if owner != DEMO_OWNER and len(chunks) > settings.MAX_CHUNKS_PER_DOC:
        raise IngestError(
            413, f"This document is too long ({len(chunks)} sections; the limit is {settings.MAX_CHUNKS_PER_DOC})."
        )

    pool = get_pool()
    async with pool.acquire() as conn:  # cheap pre-check so we don't pay for embeddings we would reject
        await _check_quota(conn, owner, len(chunks))

    try:
        vectors = await embed_documents([c.content for c in chunks], title=title)
    except EmbeddingError:
        raise IngestError(502, "The embedding service is unavailable. Try again in a minute.")

    async with pool.acquire() as conn:
        async with conn.transaction():
            if owner != DEMO_OWNER:
                await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", owner)
                await _check_quota(conn, owner, len(chunks))
            if replace:
                await conn.execute("DELETE FROM documents WHERE owner = $1 AND doc_key = $2", owner, doc_key)
            try:
                doc_id = await conn.fetchval(
                    """
                    INSERT INTO documents (owner, doc_key, title, filename, size_bytes, n_chunks)
                    VALUES ($1, $2, $3, $4, $5, $6) RETURNING id
                    """,
                    owner, doc_key, title, filename, size_bytes, len(chunks),
                )
            except asyncpg.UniqueViolationError:
                raise IngestError(409, "You already added this document.")
            await conn.executemany(
                """
                INSERT INTO chunks (document_id, owner, chunk_index, content, embedding)
                VALUES ($1, $2, $3, $4, $5::vector)
                """,
                [(doc_id, owner, c.index, c.content, to_pg(v)) for c, v in zip(chunks, vectors)],
            )
    return {"id": str(doc_id), "title": title, "doc_key": doc_key, "n_chunks": len(chunks)}
