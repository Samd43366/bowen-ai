"""Embeddings through a hosted API (Gemini) or a deterministic fake for tests and offline dev.

The request shape follows Google's current docs: per-request settings go in
`embedContentConfig`. If the API rejects that field, the client falls back once to the
older top-level fields. Vectors are compared with cosine distance, so the length of the
vector (which is not normalised below 3072 dimensions) does not matter.
"""

import asyncio
import hashlib
import logging
import math
import re

import httpx

from app.config import settings

log = logging.getLogger("bowenai.embeddings")

_BASE = "https://generativelanguage.googleapis.com/v1beta"
_BATCH = 50
_style = "new"  # "new" = embedContentConfig, "legacy" = top-level fields


class EmbeddingError(RuntimeError):
    pass


def to_pg(vector: list[float]) -> str:
    """pgvector text literal."""
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


# ---------- fake embedder (tests, offline development) ----------

_WORD = re.compile(r"[a-z0-9]+")


def _fake(text: str) -> list[float]:
    dim = settings.EMBEDDING_DIM
    vec = [0.0] * dim
    for word in _WORD.findall(text.lower()):
        h = int.from_bytes(hashlib.md5(word.encode()).digest()[:8], "big")
        vec[h % dim] += 1.0 if (h >> 63) & 1 else -1.0
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


# ---------- Gemini ----------


def _request(text: str, task: str, title: str | None) -> dict:
    model = f"models/{settings.EMBEDDING_MODEL}"
    config: dict = {"taskType": task, "outputDimensionality": settings.EMBEDDING_DIM}
    if title and task == "RETRIEVAL_DOCUMENT":
        config["title"] = title[:200]
    body: dict = {"model": model, "content": {"parts": [{"text": text}]}}
    if _style == "new":
        body["embedContentConfig"] = config
    else:
        body.update(config)
    return body


async def _post(client: httpx.AsyncClient, path: str, payload_factory) -> dict:
    global _style
    url = f"{_BASE}/models/{settings.EMBEDDING_MODEL}:{path}"
    headers = {"x-goog-api-key": settings.GEMINI_API_KEY, "Content-Type": "application/json"}
    last = "unknown error"
    for attempt in range(4):
        try:
            resp = await client.post(url, headers=headers, json=payload_factory())
        except httpx.HTTPError as exc:
            last = type(exc).__name__
        else:
            if resp.status_code == 200:
                return resp.json()
            last = f"HTTP {resp.status_code}"
            if resp.status_code == 400 and _style == "new" and "embedContentConfig" in resp.text:
                log.warning("API rejected embedContentConfig; switching to legacy request fields")
                _style = "legacy"
                continue
            if resp.status_code not in (429, 500, 502, 503, 504):
                log.error("embedding request failed: %s %s", resp.status_code, resp.text[:300])
                break
        await asyncio.sleep(1.5 * (2 ** attempt))
    raise EmbeddingError(f"Embedding service failed ({last})")


async def _gemini(texts: list[str], task: str, titles: list[str | None]) -> list[list[float]]:
    if not settings.GEMINI_API_KEY:
        raise EmbeddingError("GEMINI_API_KEY is not set")
    out: list[list[float]] = []
    async with httpx.AsyncClient(timeout=30) as client:
        for start in range(0, len(texts), _BATCH):
            batch = texts[start:start + _BATCH]
            batch_titles = titles[start:start + _BATCH]
            data = await _post(
                client,
                "batchEmbedContents",
                lambda b=batch, t=batch_titles: {"requests": [_request(x, task, ti) for x, ti in zip(b, t)]},
            )
            vectors = [e["values"] for e in data.get("embeddings", [])]
            if len(vectors) != len(batch) or any(len(v) != settings.EMBEDDING_DIM for v in vectors):
                raise EmbeddingError("Embedding service returned an unexpected response")
            out.extend(vectors)
    return out


async def embed_documents(texts: list[str], title: str | None = None) -> list[list[float]]:
    if not texts:
        return []
    if settings.EMBEDDING_PROVIDER == "fake":
        return [_fake(t) for t in texts]
    return await _gemini(texts, "RETRIEVAL_DOCUMENT", [title] * len(texts))


async def embed_query(text: str) -> list[float]:
    if settings.EMBEDDING_PROVIDER == "fake":
        return _fake(text)
    return (await _gemini([text], "RETRIEVAL_QUERY", [None]))[0]
