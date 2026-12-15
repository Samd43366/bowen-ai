-- Applied idempotently at startup. {dim} is filled from EMBEDDING_DIM.
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS users (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email          text NOT NULL,            -- always stored lower-case
    name           text NOT NULL,
    password_hash  text NOT NULL,
    role           text NOT NULL DEFAULT 'student' CHECK (role IN ('student', 'staff', 'admin')),
    level          text,
    department     text,
    email_verified boolean NOT NULL DEFAULT false,
    disabled       boolean NOT NULL DEFAULT false,
    failed_logins  integer NOT NULL DEFAULT 0,
    locked_until   timestamptz,
    created_at     timestamptz NOT NULL DEFAULT now(),
    last_login_at  timestamptz
);
CREATE UNIQUE INDEX IF NOT EXISTS users_email_key ON users (email);

-- The token itself is never stored, only its sha256.
CREATE TABLE IF NOT EXISTS auth_sessions (
    id          text PRIMARY KEY,
    user_id     uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL,
    user_agent  text
);
CREATE INDEX IF NOT EXISTS auth_sessions_user_idx ON auth_sessions (user_id);
CREATE INDEX IF NOT EXISTS auth_sessions_expires_idx ON auth_sessions (expires_at);

-- One live code per user and purpose. Only an HMAC of the code is stored.
CREATE TABLE IF NOT EXISTS otp_codes (
    user_id     uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    purpose     text NOT NULL CHECK (purpose IN ('verify', 'reset')),
    code_hash   text NOT NULL,
    expires_at  timestamptz NOT NULL,
    attempts    integer NOT NULL DEFAULT 0,
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, purpose)
);

CREATE TABLE IF NOT EXISTS documents (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    title           text NOT NULL,
    category        text NOT NULL DEFAULT 'General',
    filename        text,
    content_type    text,
    size_bytes      integer,
    status          text NOT NULL DEFAULT 'processing' CHECK (status IN ('processing', 'ready', 'failed')),
    error           text,
    n_chunks        integer NOT NULL DEFAULT 0,
    allow_download  boolean NOT NULL DEFAULT true,
    uploaded_by     uuid REFERENCES users (id) ON DELETE SET NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS documents_status_idx ON documents (status);

-- The original file, so a source card can link to it.
CREATE TABLE IF NOT EXISTS document_files (
    document_id  uuid PRIMARY KEY REFERENCES documents (id) ON DELETE CASCADE,
    data         bytea NOT NULL
);

CREATE TABLE IF NOT EXISTS chunks (
    id           bigserial PRIMARY KEY,
    document_id  uuid NOT NULL REFERENCES documents (id) ON DELETE CASCADE,
    chunk_index  integer NOT NULL,
    heading      text NOT NULL DEFAULT '',
    content      text NOT NULL,
    tsv          tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
    embedding    vector({dim}) NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_doc_idx ON chunks (document_id);
CREATE INDEX IF NOT EXISTS chunks_tsv_idx ON chunks USING gin (tsv);
CREATE INDEX IF NOT EXISTS chunks_embedding_hnsw ON chunks USING hnsw (embedding vector_cosine_ops);

CREATE TABLE IF NOT EXISTS conversations (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    title       text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS conversations_user_idx ON conversations (user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS messages (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    conversation_id  uuid NOT NULL REFERENCES conversations (id) ON DELETE CASCADE,
    role             text NOT NULL CHECK (role IN ('user', 'assistant')),
    content          text NOT NULL,
    sources          jsonb,
    unanswered       boolean NOT NULL DEFAULT false,
    created_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS messages_conv_idx ON messages (conversation_id, created_at);

CREATE TABLE IF NOT EXISTS feedback (
    id          bigserial PRIMARY KEY,
    message_id  uuid NOT NULL REFERENCES messages (id) ON DELETE CASCADE,
    user_id     uuid REFERENCES users (id) ON DELETE SET NULL,
    kind        text NOT NULL CHECK (kind IN ('helpful', 'wrong')),
    note        text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (message_id, user_id)
);

-- Questions the documents could not answer, for administrators to act on.
CREATE TABLE IF NOT EXISTS unanswered_questions (
    id           bigserial PRIMARY KEY,
    question     text NOT NULL,
    user_id      uuid REFERENCES users (id) ON DELETE SET NULL,
    status       text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
    created_at   timestamptz NOT NULL DEFAULT now(),
    resolved_by  uuid REFERENCES users (id) ON DELETE SET NULL,
    resolved_at  timestamptz
);
CREATE INDEX IF NOT EXISTS unanswered_status_idx ON unanswered_questions (status, created_at DESC);

CREATE TABLE IF NOT EXISTS audit_log (
    id           bigserial PRIMARY KEY,
    actor_id     uuid REFERENCES users (id) ON DELETE SET NULL,
    actor_email  text,
    action       text NOT NULL,
    target       text,
    detail       jsonb,
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS audit_created_idx ON audit_log (created_at DESC);

-- ===================== Announcements =====================

-- The university's structure. Editable by an administrator; nothing here is hard-coded.
--   college     top level unit
--   department  belongs to a college
--   office      a university-wide sender such as the Registry or Student Support Services
CREATE TABLE IF NOT EXISTS orgs (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    kind        text NOT NULL CHECK (kind IN ('college', 'department', 'office')),
    name        text NOT NULL,
    short_name  text,
    parent_id   uuid REFERENCES orgs (id) ON DELETE CASCADE,
    active      boolean NOT NULL DEFAULT true,
    created_at  timestamptz NOT NULL DEFAULT now(),
    CHECK ((kind = 'department') = (parent_id IS NOT NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS orgs_name_key ON orgs (kind, lower(name), COALESCE(parent_id, '00000000-0000-0000-0000-000000000000'));

CREATE TABLE IF NOT EXISTS courses (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code           text NOT NULL,
    title          text NOT NULL,
    department_id  uuid NOT NULL REFERENCES orgs (id) ON DELETE CASCADE,
    active         boolean NOT NULL DEFAULT true,
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (department_id, code)
);

-- One class = one course taught in one session. Students join with the code the lecturer shares.
CREATE TABLE IF NOT EXISTS classes (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    course_id   uuid NOT NULL REFERENCES courses (id) ON DELETE CASCADE,
    session     text NOT NULL,
    join_code   text NOT NULL UNIQUE,
    created_by  uuid REFERENCES users (id) ON DELETE SET NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    UNIQUE (course_id, session)
);

CREATE TABLE IF NOT EXISTS class_members (
    class_id   uuid NOT NULL REFERENCES classes (id) ON DELETE CASCADE,
    user_id    uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    joined_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (class_id, user_id)
);
CREATE INDEX IF NOT EXISTS class_members_user_idx ON class_members (user_id);

-- Where a student says they belong. Self-declared until a roster import is permitted.
ALTER TABLE users ADD COLUMN IF NOT EXISTS college_id uuid REFERENCES orgs (id) ON DELETE SET NULL;
ALTER TABLE users ADD COLUMN IF NOT EXISTS department_id uuid REFERENCES orgs (id) ON DELETE SET NULL;

-- A role is a claim until someone with authority confirms it.
--   office           scope_type 'office'      (an office row)
--   college_officer  scope_type 'college'
--   dept_officer     scope_type 'department'
--   lecturer         scope_type 'course'
--   class_rep        scope_type 'class'
CREATE TABLE IF NOT EXISTS role_grants (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id       uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    role          text NOT NULL CHECK (role IN ('office', 'college_officer', 'dept_officer', 'lecturer', 'class_rep')),
    scope_type    text NOT NULL CHECK (scope_type IN ('office', 'college', 'department', 'course', 'class')),
    scope_id      uuid NOT NULL,
    status        text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'active', 'rejected', 'revoked')),
    note          text,
    requested_at  timestamptz NOT NULL DEFAULT now(),
    decided_by    uuid REFERENCES users (id) ON DELETE SET NULL,
    decided_at    timestamptz
);
CREATE UNIQUE INDEX IF NOT EXISTS role_grants_live_key ON role_grants (user_id, role, scope_id) WHERE status IN ('pending', 'active');
CREATE INDEX IF NOT EXISTS role_grants_user_idx ON role_grants (user_id, status);

CREATE TABLE IF NOT EXISTS announcements (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    author_id      uuid REFERENCES users (id) ON DELETE SET NULL,
    sender_label   text NOT NULL,            -- fixed at posting time, e.g. "Registry" or "Lecturer, CSC 201"
    title          text NOT NULL,
    body           text NOT NULL,
    category       text NOT NULL DEFAULT 'general'
                   CHECK (category IN ('general', 'academic', 'timetable', 'exam', 'ca', 'results', 'fees', 'welfare', 'event')),
    priority       text NOT NULL DEFAULT 'normal' CHECK (priority IN ('normal', 'urgent')),
    link_url       text,
    scope_type     text NOT NULL CHECK (scope_type IN ('university', 'college', 'department', 'course', 'class')),
    scope_id       uuid,
    level_filter   text,
    audience_size  integer NOT NULL DEFAULT 0,   -- people who matched at posting time
    status         text NOT NULL DEFAULT 'published' CHECK (status IN ('published', 'retracted')),
    retracted_by   uuid REFERENCES users (id) ON DELETE SET NULL,
    retracted_at   timestamptz,
    retract_reason text,
    expires_at     timestamptz,
    created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS announcements_feed_idx ON announcements (created_at DESC) WHERE status = 'published';
CREATE INDEX IF NOT EXISTS announcements_author_idx ON announcements (author_id, created_at DESC);

CREATE TABLE IF NOT EXISTS announcement_reads (
    announcement_id  uuid NOT NULL REFERENCES announcements (id) ON DELETE CASCADE,
    user_id          uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    read_at          timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (announcement_id, user_id)
);

CREATE TABLE IF NOT EXISTS announcement_reports (
    id               bigserial PRIMARY KEY,
    announcement_id  uuid NOT NULL REFERENCES announcements (id) ON DELETE CASCADE,
    user_id          uuid REFERENCES users (id) ON DELETE SET NULL,
    reason           text NOT NULL,
    created_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (announcement_id, user_id)
);
