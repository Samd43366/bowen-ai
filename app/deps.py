"""Request-level helpers: who is calling, and the CSRF guard."""

from fastapi import Depends, HTTPException, Request

from app.services import accounts

COOKIE = "bowenai_session"
CSRF_HEADER = "x-bowen-client"


async def csrf_guard(request: Request) -> None:
    """Browsers cannot add a custom header to a cross-site form post, so requiring one on every
    state-changing request blocks CSRF even before SameSite is considered."""
    if request.method not in {"GET", "HEAD", "OPTIONS"} and request.headers.get(CSRF_HEADER) != "1":
        raise HTTPException(403, "Missing client header.")


async def optional_user(request: Request):
    return await accounts.user_for_token(request.cookies.get(COOKIE))


async def require_user(user=Depends(optional_user)):
    if user is None:
        raise HTTPException(401, "Sign in to continue.")
    return user


async def require_admin(user=Depends(require_user)):
    if user["role"] != "admin":
        raise HTTPException(403, "Administrators only.")
    return user


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"
