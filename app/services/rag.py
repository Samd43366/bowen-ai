"""The question-answering pipeline. Yields plain dict events; the route turns them into NDJSON.

Events: {"type": "sources"|"token"|"done"|"error", ...}
"""

import logging
from collections.abc import AsyncIterator

from app.config import settings
from app.services import llm
from app.services.embeddings import EmbeddingError
from app.services.retrieval import retrieve

log = logging.getLogger("bowenai.rag")


def no_answer_message() -> str:
    return f"I couldn't find anything in the documents about that. {settings.HANDOVER_TEXT}"


def _excerpt(content: str, limit: int = 420) -> str:
    """Drop the stored 'Title › Section' header line and shorten for display."""
    head, sep, body = content.partition("\n\n")
    text = body if sep else head
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


async def answer_stream(question: str, history: list[dict], owner: str) -> AsyncIterator[dict]:
    try:
        standalone = await llm.contextualize(question, history)
        chunks = await retrieve(standalone, owner, settings.TOP_K)
    except EmbeddingError:
        yield {"type": "error", "message": "Search is unavailable right now. Try again in a minute."}
        return
    except Exception:
        log.exception("retrieval failed")
        yield {"type": "error", "message": "Something went wrong while searching the documents."}
        return

    yield {
        "type": "sources",
        "data": [
            {
                "n": i,
                "doc_key": c["doc_key"],
                "title": c["title"],
                "chunk_index": c["chunk_index"],
                "score": round(float(c["score"]), 5),
                "excerpt": _excerpt(c["content"]),
            }
            for i, c in enumerate(chunks, 1)
        ],
    }

    if not chunks:
        yield {"type": "token", "content": no_answer_message()}
        yield {"type": "done"}
        return

    try:
        async for piece in llm.stream_answer(question, history, chunks):
            yield {"type": "token", "content": piece}
    except llm.LLMError as exc:
        yield {"type": "error", "message": str(exc)}
        return
    yield {"type": "done"}
