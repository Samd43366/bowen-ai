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
from app.routes.admin import router as admin_router
from app.routes.auth import router as auth_router
from app.routes.chat import router as chat_router
from app.routes.notices import router as notices_router
from app.routes.org import router as org_router
from app.security import SecurityHeadersMiddleware, UploadLimitMiddleware
from app.services import accounts

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("bowenai")

_CLEANUP_EVERY_SECONDS = 3600


async def _cleanup_loop() -> None:
    while True:
        try:
            await accounts.purge_expired()
        except Exception:
            log.exception("cleanup failed")
        await asyncio.sleep(_CLEANUP_EVERY_SECONDS)


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings.check_production()
    await db.init_pool()
    await db.init_schema()
    cleanup = asyncio.create_task(_cleanup_loop())
    try:
        yield
    finally:
        cleanup.cancel()
        await db.close_pool()


# Interactive API docs load scripts from a CDN, which the strict CSP blocks, so they are off.
app = FastAPI(title=settings.APP_NAME, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

app.add_middleware(UploadLimitMiddleware, prefix="/api/admin/documents", max_bytes=settings.MAX_UPLOAD_BYTES + 65_536)
app.add_middleware(SecurityHeadersMiddleware)
if settings.allowed_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
        allow_headers=["Content-Type", "X-Bowen-Client"],
    )

app.include_router(auth_router)
app.include_router(chat_router)

app.include_router(admin_router)
app.include_router(org_router)
app.include_router(notices_router)


@app.get("/health")
async def health():
    try:
        await db.get_pool().fetchval("SELECT 1")
    except Exception:
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ok"}


frontend = Path(__file__).resolve().parent.parent / "frontend"
frontend.mkdir(exist_ok=True)
# Mounted last so it never shadows the API routes.
app.mount("/", StaticFiles(directory=frontend, html=True), name="frontend")
