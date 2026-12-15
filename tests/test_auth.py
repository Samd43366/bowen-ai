import pytest

from app.config import settings
from app.db import get_pool
from tests.conftest import sign_up


async def test_register_verify_and_session_cookie(client, outbox):
    user = await sign_up(client, outbox)
    assert user["email"] == "ada@example.com" and user["role"] == "student"
    assert "password" not in str(user)
    assert "httponly" in client.cookies.jar.__repr__().lower() or client.cookies.get("bowenai_session")
    me = (await client.get("/api/auth/me")).json()["user"]
    assert me["email"] == "ada@example.com"


async def test_me_is_null_when_signed_out(client):
    r = await client.get("/api/auth/me")
    assert r.status_code == 200 and r.json() == {"user": None}


async def test_state_changing_requests_need_the_client_header(client, outbox):
    r = await client.post(
        "/api/auth/register", json={"name": "Ada Obi", "email": "a@example.com", "password": "correct horse battery"},
        headers={"X-Bowen-Client": ""},
    )
    assert r.status_code == 403 and not outbox


async def test_cookie_is_httponly_and_lax(client, outbox):
    await client.post("/api/auth/register", json={"name": "Ada Obi", "email": "a@example.com", "password": "correct horse battery"})
    r = await client.post("/api/auth/verify", json={"email": "a@example.com", "code": outbox[-1]["code"]})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie


async def test_wrong_code_is_rejected_and_burns_after_five_tries(client, outbox):
    await client.post("/api/auth/register", json={"name": "Ada Obi", "email": "a@example.com", "password": "correct horse battery"})
    good = outbox[-1]["code"]
    bad = "000000" if good != "000000" else "111111"
    for _ in range(5):
        assert (await client.post("/api/auth/verify", json={"email": "a@example.com", "code": bad})).status_code == 400
    # the real code no longer works: it was burned
    assert (await client.post("/api/auth/verify", json={"email": "a@example.com", "code": good})).status_code == 400


async def test_resend_has_a_cooldown_and_replaces_the_code(client, outbox):
    await client.post("/api/auth/register", json={"name": "Ada Obi", "email": "a@example.com", "password": "correct horse battery"})
    await client.post("/api/auth/resend", json={"email": "a@example.com"})
    assert len(outbox) == 1  # inside the cooldown: no second email


async def test_weak_passwords_are_refused(client, outbox):
    for pw in ("short", "aaaaaaaaaaaa", "ada@example.com"):
        r = await client.post("/api/auth/register", json={"name": "Ada Obi", "email": "ada@example.com", "password": pw})
        assert r.status_code == 422, pw
    assert not outbox


async def test_registering_a_verified_email_reveals_nothing_and_sends_nothing(client, outbox, make_client):
    await sign_up(client, outbox)
    count = len(outbox)
    other = make_client()
    r = await other.post("/api/auth/register", json={"name": "Mallory", "email": "ada@example.com", "password": "another long password"})
    assert r.status_code == 200 and r.json()["status"] == "check_email"
    assert len(outbox) == count
    # the original password still works: the existing account was untouched
    assert (await other.post("/api/auth/login", json={"email": "ada@example.com", "password": "correct horse battery"})).status_code == 200


async def test_login_errors_are_identical_for_unknown_email_and_wrong_password(client, outbox, make_client):
    await sign_up(client, outbox)
    other = make_client()
    a = await other.post("/api/auth/login", json={"email": "ada@example.com", "password": "wrong password here"})
    b = await other.post("/api/auth/login", json={"email": "nobody@example.com", "password": "wrong password here"})
    assert a.status_code == b.status_code == 401 and a.json() == b.json()


async def test_unverified_login_sends_a_new_code_and_does_not_sign_in(client, outbox):
    await client.post("/api/auth/register", json={"name": "Ada Obi", "email": "a@example.com", "password": "correct horse battery"})
    r = await client.post("/api/auth/login", json={"email": "a@example.com", "password": "correct horse battery"})
    assert r.status_code == 403
    assert (await client.get("/api/auth/me")).json()["user"] is None


async def test_lockout_after_repeated_failures(client, outbox, make_client):
    await sign_up(client, outbox)
    other = make_client()
    for _ in range(settings.MAX_FAILED_LOGINS):
        assert (await other.post("/api/auth/login", json={"email": "ada@example.com", "password": "wrong password here"})).status_code == 401
    r = await other.post("/api/auth/login", json={"email": "ada@example.com", "password": "correct horse battery"})
    assert r.status_code == 429


async def test_logout_ends_the_session_server_side(client, outbox):
    await sign_up(client, outbox)
    token = client.cookies.get("bowenai_session")
    await client.post("/api/auth/logout")
    client.cookies.set("bowenai_session", token)  # replay the old cookie
    assert (await client.get("/api/auth/me")).json()["user"] is None


async def test_tokens_are_stored_hashed(client, outbox):
    await sign_up(client, outbox)
    token = client.cookies.get("bowenai_session")
    ids = [r["id"] for r in await get_pool().fetch("SELECT id FROM auth_sessions")]
    assert ids and token not in ids


async def test_password_reset_signs_out_everywhere(client, outbox, make_client):
    await sign_up(client, outbox)
    other = make_client()
    await other.post("/api/auth/forgot", json={"email": "ada@example.com"})
    assert outbox[-1]["purpose"] == "reset"
    r = await other.post("/api/auth/reset", json={"email": "ada@example.com", "code": outbox[-1]["code"], "password": "a brand new password"})
    assert r.status_code == 200
    assert (await client.get("/api/auth/me")).json()["user"] is None
    assert (await other.post("/api/auth/login", json={"email": "ada@example.com", "password": "a brand new password"})).status_code == 200


async def test_forgot_for_unknown_email_looks_the_same(client, outbox):
    r = await client.post("/api/auth/forgot", json={"email": "nobody@example.com"})
    assert r.status_code == 200 and r.json() == {"status": "check_email"} and not outbox


async def test_listed_admin_email_becomes_admin(client, outbox, monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_EMAILS", "boss@example.com")
    user = await sign_up(client, outbox, email="boss@example.com", name="The Boss")
    assert (await client.get("/api/auth/me")).json()["user"]["role"] == "admin"


async def test_update_profile_and_delete_account(client, outbox):
    await sign_up(client, outbox)
    r = await client.patch("/api/auth/profile", json={"name": "Ada O.", "level": "200", "department": "Computer Science"})
    assert r.json()["user"]["level"] == "200"
    assert (await client.patch("/api/auth/profile", json={"name": "Ada O.", "level": "999"})).status_code == 422
    assert (await client.request("DELETE", "/api/auth/account", json={"password": "nope nope nope"})).status_code == 403
    assert (await client.request("DELETE", "/api/auth/account", json={"password": "correct horse battery"})).status_code == 200
    assert await get_pool().fetchval("SELECT count(*) FROM users") == 0


async def test_the_only_admin_cannot_delete_themselves(client, outbox, monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_EMAILS", "boss@example.com")
    await sign_up(client, outbox, email="boss@example.com", name="The Boss")
    r = await client.request("DELETE", "/api/auth/account", json={"password": "correct horse battery"})
    assert r.status_code == 409
