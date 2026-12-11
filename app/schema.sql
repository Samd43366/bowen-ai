-- Applied idempotently at startup. {dim} is filled from EMBEDDING_DIM.
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS sessions (
    id          text PRIMARY KEY,            -- sha256 of the token; the token itself is never stored
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_expires_idx ON sessions (expires_at);

-- owner is 'demo' for the shared sample library, otherwise a sessions.id.
CREATE TABLE IF NOT EXISTS documents (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner       text NOT NULL,
    doc_key     text NOT NULL,
    title       text NOT NULL,
    filename    text,
    size_bytes  integer,
    n_chunks    integer NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, owner),
    UNIQUE (owner, doc_key)
);
CREATE INDEX IF NOT EXISTS documents_owner_idx ON documents (owner);

-- The composite foreign key makes the database itself guarantee that a chunk's
-- owner always equals its document's owner.
CREATE TABLE IF NOT EXISTS chunks (
    id           bigserial PRIMARY KEY,
    document_id  uuid NOT NULL,
    owner        text NOT NULL,
    chunk_index  integer NOT NULL,
    content      text NOT NULL,
    tsv          tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
    embedding    vector({dim}) NOT NULL,
    FOREIGN KEY (document_id, owner) REFERENCES documents (id, owner) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS chunks_owner_idx ON chunks (owner);
CREATE INDEX IF NOT EXISTS chunks_doc_idx ON chunks (document_id);
CREATE INDEX IF NOT EXISTS chunks_tsv_idx ON chunks USING gin (tsv);
CREATE INDEX IF NOT EXISTS chunks_embedding_hnsw ON chunks USING hnsw (embedding vector_cosine_ops);
