import os

# Must run before any `app` import. The test suite truncates tables, so it only ever
# talks to a database whose name contains "test".
TEST_DSN = os.environ.get("TEST_DATABASE_URL", "postgresql://postgres:test@127.0.0.1:5432/bowenai_test")
if "test" not in TEST_DSN.rsplit("/", 1)[-1].split("?")[0]:
    raise RuntimeError("Refusing to run tests against a database whose name does not contain 'test'")
os.environ.update(
    DATABASE_URL=TEST_DSN,
    EMBEDDING_PROVIDER="fake",
    EMBEDDING_DIM="768",
    GROQ_API_KEY="test-key",
    GEMINI_API_KEY="",
    ASK_RATE_LIMIT="100000/minute",
    UPLOAD_RATE_LIMIT="100000/hour",
    SESSION_RATE_LIMIT="100000/hour",
    APP_NAME="Bowen AI",
    HANDOVER_TEXT="Contact support.",
)

import pytest_asyncio  # noqa: E402

from app import db  # noqa: E402


@pytest_asyncio.fixture(scope="session", autouse=True)
async def database():
    await db.init_pool()
    await db.init_schema()
    yield
    await db.close_pool()


@pytest_asyncio.fixture(autouse=True)
async def clean_tables(database):
    async with db.get_pool().acquire() as conn:
        await conn.execute("TRUNCATE chunks, documents, sessions RESTART IDENTITY CASCADE")
    yield
