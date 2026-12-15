# Bowen AI

A document-grounded assistant for students. Administrators upload the handbook, fee schedule and calendar; students ask questions and get answers drawn only from those documents. When the documents do not cover a question, the assistant says so, points to the right office, and logs the question for administrators.

> **Independent student project. Not affiliated with or endorsed by Bowen University.** The sample documents in `sample_docs/` describe a fictional institution.

## What it does

- **Chat** with streamed answers, saved conversations for signed-in users, "this helped / report a wrong answer" feedback.
- **Sources**: every answer is retrieved from specific document passages. How students see them is a setting (`CITATIONS`: hidden, collapsed or visible); administrators always see them.
- **Accounts**: email and password (Argon2id), 6-digit email verification, password reset, server-side sessions in an httpOnly cookie, lockout after repeated failures.
- **Admin area**: upload / replace / remove documents (PDF, Word, text, Markdown) with indexing status, unanswered questions, feedback review, users and roles, activity log.
- **Retrieval**: Postgres + pgvector, hybrid (vector + full-text) search fused with reciprocal rank fusion.
- **Announcements (backend done, screens not yet built)**: an editable university structure (colleges, departments, offices, courses, classes), roles that are claims until a person with authority confirms them, notices that can only go down the tree, a per-person feed with read receipts, retract, report, rate limits, a "this will reach N people" confirmation, and an audit trail. Results notices must link to the official portal and cannot carry individual scores.

## Run it locally

You need Python 3.12+ and Postgres 16 with pgvector.

```bash
docker run -d --name bowen-pg -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=bowenai -p 5432:5432 pgvector/pgvector:pg16
pip install -r requirements.txt
cp .env.example .env        # then add GROQ_API_KEY and GEMINI_API_KEY, and your email in ADMIN_EMAILS
python -m scripts.seed_demo # optional: load the fictional sample handbook
uvicorn app.main:app --reload
```

Open http://localhost:8000. With `MAIL_PROVIDER=console` the verification code is printed in the server log. Sign up with an email listed in `ADMIN_EMAILS` to get the admin area at `/admin.html`.

## Tests

```bash
pip install -r requirements-dev.txt
TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/bowenai_test python -m pytest -q
```

The suite uses offline fake embeddings and a stubbed model, and refuses to run against a database whose name does not contain `test` (it truncates tables).

## Configuration

Everything is an environment variable; see `.env.example`. In production (`APP_ENV=production`) the app refuses to start without a 32+ character `SECRET_KEY` and a real mail provider.

## Security notes

- Strict CSP: scripts and styles from this origin only (plus Google Fonts); no inline script.
- State-changing requests require an `X-Bowen-Client` header (CSRF defence) on top of `SameSite=Lax`.
- Passwords, codes and session tokens are stored hashed. Login and verification errors do not reveal whether an email has an account.
- Prompts treat documents, history and the user's message as untrusted text. Free-tier model providers may train on prompts: do not load real student records.
- Rate limits are in memory, per process. Move them to Redis before running more than one instance.

## Announcements: who can do what

| Role | Posts to | Confirmed by |
|---|---|---|
| Administrator | anyone | `ADMIN_EMAILS` |
| Office (Registry, Student Support Services, ...) | university, any college or department | an administrator |
| College officer | their college and everything in it | an administrator |
| Department officer | their department, its courses and classes | a college officer above them, or an administrator |
| Lecturer | their course and its classes | a department or college officer, or an administrator |
| Class rep | their class | their lecturer, a department or college officer, or an administrator |

Everyone starts as a student. Picking a role is a request; it grants nothing until the right person confirms it. Students join a class with the code their lecturer or class rep shares. Try it with the fictional structure: `python -m scripts.seed_org`.

Known limits: if someone loses a role, people they confirmed keep theirs until revoked; students declare their own college, department and level until a roster import is permitted; delivery is the in-app feed only (email and phone push come next).

## Status

Tested here: backend (automated tests against real Postgres with pgvector) and the full browser flow (guest chat, sign-up, verification, saved chats, admin upload) in Chromium with a stubbed model. **Not yet tested:** real Groq and Gemini calls, real email delivery, the Docker image, and a hosted deployment.

## Layout

```
app/        FastAPI app: routes/, services/ (accounts, ingest, retrieval, rag, llm, mailer), schema.sql
frontend/   Static pages and vanilla JS (no build step): chat, sign-in, admin, terms
scripts/    seed_demo.py, seed_org.py
sample_docs/ Fictional sample handbook
tests/
```
