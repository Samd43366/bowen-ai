# Bowen AI

A retrieval-augmented question-answering assistant. Upload a document (PDF, Word, text or Markdown), it is split into passages and indexed, and you ask questions that are answered **only from those passages**, with numbered citations back to the source text. If the documents don't cover a question, it says so and hands over to a human instead of guessing.

> **Unofficial.** This is an independent personal project. It is not affiliated with, endorsed by, or operated by Bowen University, and it ships with no university documents, logos or scraped content. The sample library is a fictional company, Palmgrove Estates Ltd.

The demo configuration plays a customer-care assistant for that fictional real-estate company, so the behaviour that matters in customer support can be tested: not inventing prices, refusing to promise discounts or process refunds, resisting prompt injection, and not revealing customer data.

## How it works

```
upload ─► parse (pdf/docx/txt/md) ─► section-aware chunks ─► embed (Gemini) ─► Postgres + pgvector
                                                                                     │
question ─► rewrite using chat history (Groq) ─► embed ─► hybrid search ◄────────────┘
                                                              │  dense (HNSW cosine) + full-text, fused by reciprocal rank fusion, one SQL statement
                                                              ▼
                                         top passages ─► Groq Llama 3.3 70B ─► streamed answer with [n] citations
```

- **One database.** Postgres 16 with the `pgvector` extension holds sessions, documents, chunks, vectors and the full-text index. No separate vector store.
- **Hybrid retrieval.** A dense cosine search and a Postgres full-text search are ranked separately and merged with reciprocal rank fusion (k = 60). Exact terms such as prices or plot names still match when the embedding misses them.
- **Chunking.** Splits on headings and paragraphs, keeps a "Title › Heading" line on each chunk, and overlaps only inside sections that had to be split.
- **Answering.** The prompt tells the model to use only the supplied passages, cite them as `[n]`, abstain with a handover message when the passages don't answer, never take actions, and treat document text and user text as untrusted. Chat history is passed as a quoted transcript, not as assistant turns, so a visitor cannot forge earlier replies.
- **Streaming.** `/api/ask` streams newline-delimited JSON events: `sources`, `token`, `done`, `error`.

## Isolation and privacy

- The shared demo library has owner `demo`. A visitor who uploads gets a random session token; only its SHA-256 hash is stored. Uploads belong to that hash and are visible only to that session. Retrieval filters on `owner IN ('demo', <session>)`.
- A composite foreign key `(document_id, owner)` makes the database itself reject a chunk whose owner differs from its document's.
- Sessions and their documents are deleted after 24 hours (a background job runs every 10 minutes), or immediately with "Delete my uploads".
- Question and document text is sent to **Groq** (answers) and **Gemini** (embeddings). Don't upload anything confidential. See `frontend/privacy.html`.

## Limits

| Limit | Default |
|---|---|
| Upload size | 5 MB (checked from `Content-Length` and while streaming) |
| Documents per session | 5 (300 passages each, 800 per session) |
| PDF pages | 80 |
| Total visitor-upload passages, all sessions | 20,000 |
| Ask / upload / new session | 12 per minute / 6 per hour / 20 per hour per IP |
| Parse time | 25 s |

Also: file-type check by magic bytes, zip-bomb check for `.docx`, strict Content-Security-Policy (no inline scripts), no cookies.

## Run locally

You need Python 3.12+, Postgres with pgvector, a [Groq](https://console.groq.com) key and a [Gemini](https://aistudio.google.com) key.

```bash
docker run -d --name bowenai-db -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=bowenai \
  -p 5432:5432 pgvector/pgvector:pg16

python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env                 # then fill in GROQ_API_KEY and GEMINI_API_KEY

python -m scripts.seed_demo          # loads the 22 sample documents (use --fixtures for the injection test file)
uvicorn app.main:app --reload        # http://localhost:8000
```

The schema is created on startup. Changing `EMBEDDING_DIM` after data exists makes startup stop with a clear error; wipe the `chunks` table (and re-seed) to change it.

## Configuration

All settings are environment variables (see `.env.example` and `app/config.py`).

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Postgres connection string. Neon's `channel_binding` parameter is stripped automatically. |
| `GROQ_API_KEY`, `GROQ_MODEL`, `GROQ_FALLBACK_MODEL` | Answer model and the smaller model used on rate limit |
| `GEMINI_API_KEY`, `EMBEDDING_MODEL`, `EMBEDDING_DIM` | Embeddings (`gemini-embedding-001`, 768 dims) |
| `EMBEDDING_PROVIDER` | `gemini`, or `fake` (deterministic hash embeddings for tests/offline) |
| `APP_NAME`, `DISCLAIMER`, `DEMO_NOTE`, `EXAMPLE_QUESTIONS`, `HANDOVER_TEXT` | Product name and the text around it. The name lives only here. |
| `CHUNK_SIZE`, `CHUNK_OVERLAP`, `TOP_K` | Retrieval tuning |
| `MAX_*`, `*_RATE_LIMIT`, `SESSION_TTL_HOURS`, `ALLOWED_ORIGINS` | Abuse controls |

## Tests and evaluation

```bash
python -m pytest -q        # needs the Postgres above; uses a database whose name must contain "test"
```

The tests use fake embeddings and a stub LLM, so they check plumbing, isolation, limits and scoring, **not answer quality**.

Answer quality is measured separately with a 58-question set over the sample documents: answerable, multi-document, unanswerable, adversarial and fraud-safety questions (`eval/eval_set.jsonl`). It reports retrieval hit@3/@5, required facts present, valid citations, correct abstention, false abstention, numbers that appear nowhere in the corpus, injection/refusal failure markers and an optional LLM judge. See [`eval/EVAL_README.md`](eval/EVAL_README.md).

```bash
python -m scripts.seed_demo --fixtures
python -m eval.run_eval --base-url http://localhost:8000 --delay 6 --judge
```

**Measured results: not yet run against the live models.** This section gets filled in from the generated report in `eval/results/` (counts such as `31/32`, never estimates).

## Deploy

`render.yaml` and `Dockerfile` are included for Render with a free Neon or Supabase Postgres (enable the `vector` extension; the app also runs `CREATE EXTENSION IF NOT EXISTS vector`). Set `DATABASE_URL`, `GROQ_API_KEY` and `GEMINI_API_KEY` as secrets, deploy, then run `python -m scripts.seed_demo` once against the same `DATABASE_URL` (locally, or from the Render shell). The Docker image and the Render blueprint have not been built in CI yet.

## Known limitations

- Free tiers: Groq rate limits will throttle a busy demo (the app falls back to the 8B model, which is weaker); Render's free instance sleeps when idle.
- Scanned PDFs (images with no text layer) are rejected; there is no OCR.
- Tables in PDFs are extracted as plain text and may lose structure.
- pgvector older than 0.8 has no iterative index scan, so a filtered query can return fewer than `TOP_K` rows on a very large library.
- No accounts, admin panel or analytics by design. Removing a demo document means re-seeding.

## History

An earlier version of this repository was a university-specific assistant with Firebase auth, an admin panel, a Qdrant vector store and a web scraper. Those parts were removed in this rewrite; the repository now contains only the generic RAG application above.

## Layout

```
app/            FastAPI app, services (parsing, chunking, embeddings, retrieval, llm, rag), SQL schema
frontend/       static UI (vanilla JS; marked + DOMPurify vendored)
demo_corpus/    22 sample documents for the fictional Palmgrove Estates Ltd
eval/           question set, runner, injection fixture
scripts/        seed_demo.py
tests/          pytest suite
```
