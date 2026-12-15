"""Turn an uploaded file into searchable passages.

`create_document` records the file immediately (status 'processing') so an administrator sees it
at once; `process_document` parses, chunks and embeds it, then flips the status to 'ready' or
'failed' with a readable reason.
"""

import logging

from app.config import settings
from app.db import get_pool
from app.services.chunking import chunk_document
from app.services.embeddings import EmbeddingError, embed_documents, to_pg
from app.services.parsing import ParseError, extract_text

log = logging.getLogger("bowenai.ingest")


class IngestError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


async def create_document(*, title: str, category: str, filename: str, content_type: str, data: bytes,
                          allow_download: bool, uploaded_by) -> str:
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            doc_id = await conn.fetchval(
                """
                INSERT INTO documents (title, category, filename, content_type, size_bytes, allow_download, uploaded_by)
                VALUES ($1, $2, $3, $4, $5, $6, $7) RETURNING id
                """,
                title, category, filename, content_type, len(data), allow_download, uploaded_by,
            )
            await conn.execute("INSERT INTO document_files (document_id, data) VALUES ($1, $2)", doc_id, data)
    return str(doc_id)


async def replace_file(doc_id: str, *, filename: str, content_type: str, data: bytes) -> bool:
    """Swap in a new version of the file. The old passages stay searchable until the new ones are ready."""
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            updated = await conn.fetchval(
                """
                UPDATE documents SET filename = $2, content_type = $3, size_bytes = $4, status = 'processing',
                    error = NULL, updated_at = now() WHERE id = $1::uuid RETURNING 1
                """,
                doc_id, filename, content_type, len(data),
            )
            if not updated:
                return False
            await conn.execute(
                "INSERT INTO document_files (document_id, data) VALUES ($1::uuid, $2) "
                "ON CONFLICT (document_id) DO UPDATE SET data = EXCLUDED.data",
                doc_id, data,
            )
    return True


async def _fail(doc_id: str, message: str) -> None:
    await get_pool().execute(
        "UPDATE documents SET status = 'failed', error = $2, updated_at = now() WHERE id = $1::uuid", doc_id, message
    )


async def process_document(doc_id: str) -> None:
    """Never raises: any failure is recorded on the document."""
    try:
        row = await get_pool().fetchrow(
            "SELECT d.title, d.filename, f.data FROM documents d JOIN document_files f ON f.document_id = d.id "
            "WHERE d.id = $1::uuid",
            doc_id,
        )
        if row is None:
            return
        try:
            text = await extract_text(row["filename"] or "", bytes(row["data"]))
        except ParseError as exc:
            return await _fail(doc_id, exc.message)
        chunks = chunk_document(row["title"], text, settings.CHUNK_SIZE, settings.CHUNK_OVERLAP)
        if not chunks:
            return await _fail(doc_id, "No readable text found. Scanned documents are not supported.")
        if len(chunks) > settings.MAX_CHUNKS_PER_DOC:
            return await _fail(doc_id, f"This document is too long ({len(chunks)} passages, limit {settings.MAX_CHUNKS_PER_DOC}).")
        try:
            vectors = await embed_documents([c.content for c in chunks], title=row["title"])
        except EmbeddingError:
            return await _fail(doc_id, "The embedding service was unavailable. Use Replace to try again.")

        async with get_pool().acquire() as conn:
            async with conn.transaction():
                await conn.execute("DELETE FROM chunks WHERE document_id = $1::uuid", doc_id)
                await conn.executemany(
                    "INSERT INTO chunks (document_id, chunk_index, heading, content, embedding) "
                    "VALUES ($1::uuid, $2, $3, $4, $5::vector)",
                    [(doc_id, c.index, c.heading, c.content, to_pg(v)) for c, v in zip(chunks, vectors)],
                )
                await conn.execute(
                    "UPDATE documents SET status = 'ready', error = NULL, n_chunks = $2, updated_at = now() "
                    "WHERE id = $1::uuid",
                    doc_id, len(chunks),
                )
    except Exception:
        log.exception("processing %s failed", doc_id)
        await _fail(doc_id, "Unexpected error while processing this document.")
