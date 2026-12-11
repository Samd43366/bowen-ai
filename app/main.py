import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from app import db
from app.config import settings
from app.limiter import limiter
from app.routes.api import router as api_router
from app.security import SecurityHeadersMiddleware, UploadLimitMiddleware
from app.services import sessions

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("bowenai")

_CLEANUP_EVERY_SECONDS = 600


async def _cleanup_loop() -> None:
    while True:
        try:
            removed = await sessions.purge_expired()
            if removed:
                log.info("purged %d expired documents", removed)
        except Exception:
            log.exception("cleanup failed")
        await asyncio.sleep(_CLEANUP_EVERY_SECONDS)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await db.init_pool()
    await db.init_schema()
    cleanup = asyncio.create_task(_cleanup_loop())
    try:
        yield
    finally:
        cleanup.cancel()
        await db.close_pool()


# The interactive API docs load scripts from a CDN, which the strict CSP blocks, so they are off.
app = FastAPI(title=settings.APP_NAME, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

app.add_middleware(UploadLimitMiddleware, path="/api/documents", max_bytes=settings.MAX_UPLOAD_BYTES + 65_536)
app.add_middleware(SecurityHeadersMiddleware)
if settings.allowed_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type", "X-Session-Token"],
    )

app.include_router(api_router)


@app.get("/health")
async def health():
    try:
        await db.get_pool().fetchval("SELECT 1")
    except Exception:
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ok"}


# Mounted last so it never shadows the API routes.
app.mount("/", StaticFiles(directory=Path(__file__).resolve().parent.parent / "frontend", html=True), name="frontend")
