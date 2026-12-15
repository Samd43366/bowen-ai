"""Users, passwords, one-time codes and login sessions.

Secrets are never stored in the clear: passwords use Argon2id, one-time codes are kept as an
HMAC, and session tokens as a SHA-256 hash, so a database leak does not hand out access.
"""

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

import asyncpg
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.config import settings
from app.db import get_pool

_hasher = PasswordHasher()
# Verified against when the email is unknown, so "no such user" costs the same as "wrong password".
_DUMMY_HASH = _hasher.hash("not-a-real-password")

PUBLIC_FIELDS = "id, email, name, role, level, department, college_id, department_id, email_verified"


class AccountError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def now() -> datetime:
    return datetime.now(timezone.utc)


# ---------- passwords ----------

def validate_password(password: str, email: str, name: str) -> None:
    if len(password) < settings.MIN_PASSWORD_LENGTH:
        raise AccountError(422, f"Use at least {settings.MIN_PASSWORD_LENGTH} characters for your password.")
    if len(password) > 128:
        raise AccountError(422, "That password is too long (128 characters at most).")
    lowered = password.lower()
    if lowered in {email.lower(), name.lower()} or lowered.split("@")[0] == email.lower().split("@")[0]:
        raise AccountError(422, "Your password must not be your name or email.")
    if len(set(password)) < 5:
        raise AccountError(422, "Choose a less repetitive password.")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    try:
        return _hasher.verify(password_hash or _DUMMY_HASH, password) and password_hash is not None
    except (VerificationError, InvalidHashError):
        return False


# ---------- users ----------

def public_user(row) -> dict:
    return {
        "id": str(row["id"]),
        "email": row["email"],
        "name": row["name"],
        "role": row["role"],
        "level": row["level"],
        "department": row["department"],
        "college_id": str(row["college_id"]) if row["college_id"] else None,
        "department_id": str(row["department_id"]) if row["department_id"] else None,
    }


async def get_by_email(email: str, conn: asyncpg.Connection | None = None):
    q = "SELECT * FROM users WHERE email = $1"
    return await (conn or get_pool()).fetchrow(q, email.lower())


async def create_user(*, email: str, name: str, password: str, level: str | None, department: str | None):
    return await get_pool().fetchrow(
        """
        INSERT INTO users (email, name, password_hash, level, department)
        VALUES ($1, $2, $3, $4, $5) RETURNING *
        """,
        email.lower(), name, hash_password(password), level, department,
    )


async def refresh_unverified(user_id, *, name: str, password: str, level: str | None, department: str | None) -> None:
    """Someone registering again before verifying: keep the newest details."""
    await get_pool().execute(
        "UPDATE users SET name = $2, password_hash = $3, level = $4, department = $5 WHERE id = $1 AND NOT email_verified",
        user_id, name, hash_password(password), level, department,
    )


async def mark_verified(user_id) -> None:
    await get_pool().execute("UPDATE users SET email_verified = true WHERE id = $1", user_id)


async def promote_if_listed(user) -> None:
    if user["email"] in settings.admin_emails and user["role"] != "admin":
        await get_pool().execute("UPDATE users SET role = 'admin' WHERE id = $1", user["id"])


async def set_password(user_id, password: str) -> None:
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                "UPDATE users SET password_hash = $2, failed_logins = 0, locked_until = NULL WHERE id = $1",
                user_id, hash_password(password),
            )
            await conn.execute("DELETE FROM auth_sessions WHERE user_id = $1", user_id)  # sign out everywhere


async def update_profile(user_id, *, name: str, level: str | None, department: str | None):
    return await get_pool().fetchrow(
        f"UPDATE users SET name = $2, level = $3, department = $4 WHERE id = $1 RETURNING {PUBLIC_FIELDS}",
        user_id, name, level, department,
    )


async def count_other_admins(user_id) -> int:
    return await get_pool().fetchval(
        "SELECT count(*) FROM users WHERE role = 'admin' AND id <> $1 AND NOT disabled AND email_verified", user_id
    )


async def delete_user(user_id) -> None:
    await get_pool().execute("DELETE FROM users WHERE id = $1", user_id)


# ---------- login throttling ----------

def is_locked(user) -> bool:
    return bool(user["locked_until"] and user["locked_until"] > now())


async def record_failure(user_id) -> None:
    await get_pool().execute(
        """
        UPDATE users SET
            locked_until = CASE WHEN failed_logins + 1 >= $2 THEN now() + make_interval(mins => $3) ELSE locked_until END,
            failed_logins = CASE WHEN failed_logins + 1 >= $2 THEN 0 ELSE failed_logins + 1 END
        WHERE id = $1
        """,
        user_id, settings.MAX_FAILED_LOGINS, settings.LOCKOUT_MINUTES,
    )


async def record_success(user_id) -> None:
    await get_pool().execute(
        "UPDATE users SET failed_logins = 0, locked_until = NULL, last_login_at = now() WHERE id = $1", user_id
    )


# ---------- one-time codes ----------

def _hmac(user_id, purpose: str, code: str) -> str:
    key = (settings.SECRET_KEY or "development-only-secret").encode()
    return hmac.new(key, f"{user_id}:{purpose}:{code}".encode(), hashlib.sha256).hexdigest()


async def issue_code(user_id, purpose: str) -> str:
    """Create a fresh 6-digit code. Raises 429 if one was sent very recently."""
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT created_at FROM otp_codes WHERE user_id = $1 AND purpose = $2 FOR UPDATE", user_id, purpose
            )
            if row and (now() - row["created_at"]).total_seconds() < settings.OTP_RESEND_SECONDS:
                raise AccountError(429, "A code was sent a moment ago. Wait a minute before asking for another.")
            code = f"{secrets.randbelow(10**6):06d}"
            await conn.execute(
                """
                INSERT INTO otp_codes (user_id, purpose, code_hash, expires_at, attempts, created_at)
                VALUES ($1, $2, $3, $4, 0, now())
                ON CONFLICT (user_id, purpose) DO UPDATE
                SET code_hash = EXCLUDED.code_hash, expires_at = EXCLUDED.expires_at, attempts = 0, created_at = now()
                """,
                user_id, purpose, _hmac(user_id, purpose, code), now() + timedelta(minutes=settings.OTP_MINUTES),
            )
    return code


async def check_code(user_id, purpose: str, code: str) -> bool:
    """True once, for the right unexpired code. Wrong guesses are counted; too many burn the code."""
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT code_hash, expires_at, attempts FROM otp_codes WHERE user_id = $1 AND purpose = $2 FOR UPDATE",
                user_id, purpose,
            )
            if not row or row["expires_at"] < now():
                return False
            if hmac.compare_digest(row["code_hash"], _hmac(user_id, purpose, code.strip())):
                await conn.execute("DELETE FROM otp_codes WHERE user_id = $1 AND purpose = $2", user_id, purpose)
                return True
            if row["attempts"] + 1 >= settings.OTP_MAX_ATTEMPTS:
                await conn.execute("DELETE FROM otp_codes WHERE user_id = $1 AND purpose = $2", user_id, purpose)
            else:
                await conn.execute(
                    "UPDATE otp_codes SET attempts = attempts + 1 WHERE user_id = $1 AND purpose = $2", user_id, purpose
                )
            return False


# ---------- login sessions ----------

def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def create_session(user_id, user_agent: str | None) -> str:
    token = secrets.token_urlsafe(32)
    await get_pool().execute(
        "INSERT INTO auth_sessions (id, user_id, expires_at, user_agent) VALUES ($1, $2, $3, $4)",
        _token_hash(token), user_id, now() + timedelta(days=settings.SESSION_DAYS), (user_agent or "")[:200],
    )
    return token


async def user_for_token(token: str | None):
    if not token:
        return None
    return await get_pool().fetchrow(
        f"""
        SELECT u.* FROM auth_sessions s JOIN users u ON u.id = s.user_id
        WHERE s.id = $1 AND s.expires_at > now() AND NOT u.disabled AND u.email_verified
        """,
        _token_hash(token),
    )


async def end_session(token: str | None) -> None:
    if token:
        await get_pool().execute("DELETE FROM auth_sessions WHERE id = $1", _token_hash(token))


async def purge_expired() -> None:
    pool = get_pool()
    await pool.execute("DELETE FROM auth_sessions WHERE expires_at < now()")
    await pool.execute("DELETE FROM otp_codes WHERE expires_at < now() - interval '1 hour'")
    # Accounts that never confirmed their email do not need to linger.
    await pool.execute("DELETE FROM users WHERE NOT email_verified AND created_at < now() - interval '2 days'")
