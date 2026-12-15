import os

# Must run before any `app` import. The suite truncates tables, so it only ever talks to a
# database whose name contains "test".
TEST_DSN = os.environ.get("TEST_DATABASE_URL", "postgresql://postgres:test@127.0.0.1:5432/bowenai_test")
if "test" not in TEST_DSN.rsplit("/", 1)[-1].split("?")[0]:
    raise RuntimeError("Refusing to run tests against a database whose name does not contain 'test'")
os.environ.update(
    DATABASE_URL=TEST_DSN,
    EMBEDDING_PROVIDER="fake",
    EMBEDDING_DIM="768",
    GROQ_API_KEY="test-key",
    GEMINI_API_KEY="",
    MAIL_PROVIDER="console",
    APP_ENV="development",
    ADMIN_EMAILS="",
    ASK_RATE_LIMIT="100000/minute",
    GUEST_ASK_RATE_LIMIT="100000/minute",
    AUTH_RATE_LIMIT="100000/minute",
    APP_NAME="Bowen AI",
    HANDOVER_TEXT="Contact the registry.",
)

import httpx  # noqa: E402
import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402

from app import db, ratelimit  # noqa: E402

HEADERS = {"X-Bowen-Client": "1"}


@pytest_asyncio.fixture(scope="session", autouse=True)
async def database():
    await db.init_pool()
    await db.init_schema()
    yield
    await db.close_pool()


@pytest_asyncio.fixture(autouse=True)
async def clean_tables(database):
    ratelimit.reset()
    async with db.get_pool().acquire() as conn:
        await conn.execute(
            "TRUNCATE users, documents, unanswered_questions, audit_log, orgs, announcements RESTART IDENTITY CASCADE"
        )
    yield


@pytest.fixture
def outbox(monkeypatch):
    """Captures one-time codes instead of sending email."""
    sent: list[dict] = []

    async def fake_send(to, name, code, purpose):
        sent.append({"to": to, "code": code, "purpose": purpose})

    monkeypatch.setattr("app.routes.auth.send_code", fake_send)
    return sent


@pytest_asyncio.fixture
async def client():
    from app.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=HEADERS) as c:
        yield c


@pytest_asyncio.fixture
async def make_client():
    """Extra independent clients (own cookie jar), e.g. a second user."""
    from app.main import app

    opened = []

    def factory():
        c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=HEADERS)
        opened.append(c)
        return c

    yield factory
    for c in opened:
        await c.aclose()


async def sign_up(client, outbox, email="ada@example.com", name="Ada Obi", password="correct horse battery"):
    r = await client.post("/api/auth/register", json={"name": name, "email": email, "password": password})
    assert r.status_code == 200, r.text
    code = outbox[-1]["code"]
    r = await client.post("/api/auth/verify", json={"email": email, "code": code})
    assert r.status_code == 200, r.text
    return r.json()["user"]
