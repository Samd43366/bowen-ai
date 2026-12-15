import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.config import settings
from app.deps import COOKIE, client_ip, csrf_guard, optional_user, require_user
from app.db import get_pool
from app.limiter import limiter
from app.services import accounts, audit, org
from app.services.accounts import AccountError
from app.services.mailer import MailError, send_code

log = logging.getLogger("bowenai.auth")
router = APIRouter(prefix="/api/auth", dependencies=[Depends(csrf_guard)])

LEVELS = {"100", "200", "300", "400", "500", "Postgraduate", "Staff"}


class Name(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    level: str | None = None
    department: str | None = Field(default=None, max_length=80)
    department_id: UUID | None = None  # chosen from the university structure; sets college too

    @field_validator("name", "department")
    @classmethod
    def _strip(cls, v):
        return " ".join(v.split()) if v else v

    @field_validator("level")
    @classmethod
    def _level(cls, v):
        if v in (None, ""):
            return None
        if v not in LEVELS:
            raise ValueError("unknown level")
        return v


class RegisterIn(Name):
    email: EmailStr
    password: str = Field(max_length=200)


class EmailIn(BaseModel):
    email: EmailStr


class CodeIn(EmailIn):
    code: str = Field(pattern=r"^\s*\d{6}\s*$")


class LoginIn(EmailIn):
    password: str = Field(max_length=200)


class ResetIn(CodeIn):
    password: str = Field(max_length=200)


class DeleteIn(BaseModel):
    password: str = Field(max_length=200)


def _set_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        COOKIE, token, max_age=settings.SESSION_DAYS * 86400, httponly=True, samesite="lax",
        secure=settings.cookie_secure, path="/",
    )


def _clear_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE, path="/", secure=settings.cookie_secure, httponly=True, samesite="lax")


async def _send(user, purpose: str) -> None:
    try:
        code = await accounts.issue_code(user["id"], purpose)
    except AccountError as exc:
        if exc.status == 429:
            return  # a code is already on its way; say nothing different to the caller
        raise
    try:
        await send_code(user["email"], user["name"], code, purpose)
    except MailError:
        raise HTTPException(503, "We could not send the email. Try again in a few minutes.")


async def _set_department(user_id, department_id) -> None:
    try:
        async with get_pool().acquire() as conn:
            await org.set_department(conn, user_id, department_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


def _fail(exc: AccountError):
    raise HTTPException(exc.status, exc.message)


@router.post("/register")
@limiter.limit(settings.AUTH_RATE_LIMIT)
async def register(request: Request, body: RegisterIn):
    email = body.email.lower()
    try:
        accounts.validate_password(body.password, email, body.name)
    except AccountError as exc:
        _fail(exc)
    existing = await accounts.get_by_email(email)
    if existing is None:
        user = await accounts.create_user(
            email=email, name=body.name, password=body.password, level=body.level, department=body.department
        )
        await _set_department(user["id"], body.department_id)
        await _send(user, "verify")
    elif not existing["email_verified"]:
        await accounts.refresh_unverified(
            existing["id"], name=body.name, password=body.password, level=body.level, department=body.department
        )
        await _set_department(existing["id"], body.department_id)
        await _send(existing, "verify")
    # A verified account gets the same answer, so the form cannot be used to discover who has one.
    return {"status": "check_email", "email": email}


@router.post("/verify")
@limiter.limit(settings.AUTH_RATE_LIMIT)
async def verify(request: Request, response: Response, body: CodeIn):
    user = await accounts.get_by_email(body.email)
    if user is None or not await accounts.check_code(user["id"], "verify", body.code):
        raise HTTPException(400, "That code is wrong or has expired.")
    await accounts.mark_verified(user["id"])
    await accounts.promote_if_listed(user)
    token = await accounts.create_session(user["id"], request.headers.get("user-agent"))
    _set_cookie(response, token)
    fresh = await accounts.get_by_email(body.email)
    return {"user": accounts.public_user(fresh)}


@router.post("/resend")
@limiter.limit(settings.AUTH_RATE_LIMIT)
async def resend(request: Request, body: EmailIn):
    user = await accounts.get_by_email(body.email)
    if user is not None and not user["email_verified"]:
        await _send(user, "verify")
    return {"status": "check_email"}


@router.post("/login")
@limiter.limit(settings.AUTH_RATE_LIMIT)
async def login(request: Request, response: Response, body: LoginIn):
    user = await accounts.get_by_email(body.email)
    generic = HTTPException(401, "Email or password is incorrect.")
    if user is not None and accounts.is_locked(user):
        raise HTTPException(429, f"Too many failed attempts. Try again in {settings.LOCKOUT_MINUTES} minutes.")
    ok = accounts.verify_password(user["password_hash"] if user else None, body.password)
    if user is None or not ok:
        if user is not None:
            await accounts.record_failure(user["id"])
        raise generic
    if user["disabled"]:
        raise HTTPException(403, "This account has been disabled. Contact the administrator.")
    if not user["email_verified"]:
        await _send(user, "verify")
        raise HTTPException(403, "Confirm your email first. We sent a new code.")
    await accounts.record_success(user["id"])
    await accounts.promote_if_listed(user)
    token = await accounts.create_session(user["id"], request.headers.get("user-agent"))
    _set_cookie(response, token)
    return {"user": accounts.public_user(await accounts.get_by_email(body.email))}


@router.post("/logout")
async def logout(request: Request, response: Response):
    await accounts.end_session(request.cookies.get(COOKIE))
    _clear_cookie(response)
    return {"status": "signed_out"}


@router.get("/me")
async def me(user=Depends(optional_user)):
    return {"user": accounts.public_user(user) if user else None}


@router.post("/forgot")
@limiter.limit(settings.AUTH_RATE_LIMIT)
async def forgot(request: Request, body: EmailIn):
    user = await accounts.get_by_email(body.email)
    if user is not None and user["email_verified"] and not user["disabled"]:
        await _send(user, "reset")
    return {"status": "check_email"}


@router.post("/reset")
@limiter.limit(settings.AUTH_RATE_LIMIT)
async def reset(request: Request, body: ResetIn):
    user = await accounts.get_by_email(body.email)
    bad = HTTPException(400, "That code is wrong or has expired.")
    if user is None:
        raise bad
    try:
        accounts.validate_password(body.password, user["email"], user["name"])
    except AccountError as exc:
        _fail(exc)
    if not await accounts.check_code(user["id"], "reset", body.code):
        raise bad
    await accounts.set_password(user["id"], body.password)
    return {"status": "password_changed"}


@router.patch("/profile")
async def update_profile(body: Name, user=Depends(require_user)):
    row = await accounts.update_profile(user["id"], name=body.name, level=body.level, department=body.department)
    await _set_department(user["id"], body.department_id)
    row = await get_pool().fetchrow(f"SELECT {accounts.PUBLIC_FIELDS} FROM users WHERE id = $1", user["id"])
    return {"user": accounts.public_user(row)}


@router.delete("/account")
@limiter.limit(settings.AUTH_RATE_LIMIT)
async def delete_account(request: Request, response: Response, body: DeleteIn, user=Depends(require_user)):
    if not accounts.verify_password(user["password_hash"], body.password):
        raise HTTPException(403, "Password is incorrect.")
    if user["role"] == "admin":
        remaining = await accounts.count_other_admins(user["id"])
        if remaining == 0:
            raise HTTPException(409, "You are the only administrator. Make someone else an administrator first.")
    await audit.record(user, "account.delete", user["email"])
    await accounts.delete_user(user["id"])
    _clear_cookie(response)
    return {"status": "deleted"}
