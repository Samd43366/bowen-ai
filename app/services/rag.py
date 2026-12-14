"""The question-answering pipeline. Yields plain dict events; the route turns them into NDJSON.

Events: sources, token, done (carries the full text and whether it was answered), error.

The model is told to reply with the single marker NO_ANSWER_IN_DOCUMENTS when the excerpts do
not contain the answer. The first few characters are held back so the marker never reaches the
screen; the visitor sees the handover message instead and administrators get the question.
"""

import logging
from collections.abc import AsyncIterator

from app.config import settings
from app.services import llm
from app.services.embeddings import EmbeddingError
from app.services.retrieval import retrieve

log = logging.getLogger("bowenai.rag")


def no_answer_message() -> str:
    return f"I couldn't find that in the documents I have. {settings.HANDOVER_TEXT}".strip()


def _excerpt(content: str, limit: int = 420) -> str:
    """Drop the stored 'Title › Section' header line and shorten for display."""
    head, sep, body = content.partition("\n\n")
    text = body if sep else head
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def source_cards(chunks: list[dict]) -> list[dict]:
    return [
        {
            "n": i,
            "document_id": str(c["document_id"]),
            "title": c["title"],
            "heading": c["heading"] or None,
            "excerpt": _excerpt(c["content"]),
            "allow_download": bool(c["allow_download"]),
            "updated_at": c["updated_at"].isoformat(),
        }
        for i, c in enumerate(chunks, 1)
    ]


async def answer_stream(question: str, history: list[dict]) -> AsyncIterator[dict]:
    try:
        standalone = await llm.contextualize(question, history)
        chunks = await retrieve(standalone, settings.TOP_K)
    except EmbeddingError:
        yield {"type": "error", "message": "Search is unavailable right now. Try again in a minute."}
        return
    except Exception:
        log.exception("retrieval failed")
        yield {"type": "error", "message": "Something went wrong while searching the documents."}
        return

    if not chunks:
        text = no_answer_message()
        yield {"type": "sources", "data": []}
        yield {"type": "token", "content": text}
        yield {"type": "done", "text": text, "answered": False, "sources": []}
        return

    cards = source_cards(chunks)
    marker = llm.NO_ANSWER
    held = ""
    decided = False
    parts: list[str] = []

    async def abstain():
        text = no_answer_message()
        yield {"type": "sources", "data": []}
        yield {"type": "token", "content": text}
        yield {"type": "done", "text": text, "answered": False, "sources": []}

    try:
        async for piece in llm.stream_answer(question, history, chunks):
            if decided:
                parts.append(piece)
                yield {"type": "token", "content": piece}
                continue
            held += piece
            probe = held.lstrip()
            if probe.startswith(marker):
                async for ev in abstain():
                    yield ev
                return
            if marker.startswith(probe):
                continue  # still could be the marker: keep holding
            decided = True
            yield {"type": "sources", "data": cards}
            parts.append(held)
            yield {"type": "token", "content": held}
    except llm.LLMError as exc:
        yield {"type": "error", "message": str(exc)}
        return

    if not decided:  # the stream ended while everything was still held back
        if not held.strip():
            async for ev in abstain():
                yield ev
            return
        yield {"type": "sources", "data": cards}
        parts.append(held)
        yield {"type": "token", "content": held}

    yield {"type": "done", "text": "".join(parts), "answered": True, "sources": cards}
