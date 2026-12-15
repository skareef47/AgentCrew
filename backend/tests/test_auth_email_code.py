"""Phase 10: passwordless email-code sign-in.

Tests run with AUTH_CODE_DEV_DELIVERY=true so the request response carries
the code (local dev mode only) — no mail server needed. The minted access
token is exercised against the real AUTH_MODE=jwt path.
"""
from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings

API = "/api/v1"


@pytest.fixture(autouse=True)
def _email_code_settings(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "auth_mode", "jwt")
    monkeypatch.setattr(s, "auth_secret", "test-secret-for-phase10")
    monkeypatch.setattr(s, "auth_code_dev_delivery", True)
    monkeypatch.setattr(s, "smtp_host", "")
    monkeypatch.setattr(s, "auth_code_ttl_seconds", 600)
    monkeypatch.setattr(s, "auth_code_resend_cooldown_seconds", 30)
    monkeypatch.setattr(s, "auth_code_max_attempts", 5)


@pytest_asyncio.fixture
async def jwt_client(db_engine, monkeypatch):
    """Client whose requests carry a minted token for a given email."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.database.session import get_db
    from app.main import app
    from app.security.identity import get_or_create_internal_user
    from app.services.auth_service import issue_access_token

    session_factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)

    async def override_get_db():
        async with session_factory() as session:
            yield session

    import app.database.session as session_module

    monkeypatch.setattr(session_module, "async_session_factory", session_factory)
    app.dependency_overrides[get_db] = override_get_db

    async with session_factory() as db:
        user = await get_or_create_internal_user(db, "email:owner@example.com", "owner@example.com", "Owner")
        await db.commit()
        token, _ = issue_access_token(user)

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        headers={"Authorization": f"Bearer {token}"},
    ) as ac:
        yield ac
    app.dependency_overrides.clear()


async def _request_code(client, email="person@example.com", invitation_token=None):
    body = {"email": email}
    if invitation_token:
        body["invitation_token"] = invitation_token
    resp = await client.post(f"{API}/auth/email-code/request", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _verify(client, email, code, invitation_token=None):
    body = {"email": email, "code": code}
    if invitation_token:
        body["invitation_token"] = invitation_token
    return await client.post(f"{API}/auth/email-code/verify", json=body)


async def test_request_and_verify_happy_path(client):
    data = await _request_code(client)
    assert data["dev_code"]  # dev delivery mode only
    code = data["dev_code"]

    resp = await _verify(client, "person@example.com", code)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["access_token"]
    assert body["user"]["email"] == "person@example.com"
    assert body["joined_workspace"] is None


async def test_code_is_single_use(client):
    code = (await _request_code(client))["dev_code"]
    first = await _verify(client, "person@example.com", code)
    assert first.status_code == 200
    second = await _verify(client, "person@example.com", code)
    assert second.status_code == 401


async def test_wrong_code_rejected_and_attempts_capped(client):
    code = (await _request_code(client))["dev_code"]
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(5):
        resp = await _verify(client, "person@example.com", wrong)
        assert resp.status_code == 401
    # Even the right code is now refused: attempts exhausted.
    resp = await _verify(client, "person@example.com", code)
    assert resp.status_code == 429


async def test_resend_cooldown(client):
    await _request_code(client)
    resp = await client.post(f"{API}/auth/email-code/request", json={"email": "person@example.com"})
    assert resp.status_code == 429


async def test_expired_code_rejected(client, monkeypatch):
    from datetime import timedelta

    from sqlalchemy import select

    from app.database.base import utcnow
    from app.models.email_code import EmailSignInCode

    code = (await _request_code(client))["dev_code"]

    # Force expiry in the DB.
    import app.database.session as session_module

    factory = session_module.async_session_factory
    async with factory() as db:
        result = await db.execute(select(EmailSignInCode).where(EmailSignInCode.email == "person@example.com"))
        row = result.scalar_one()
        row.expires_at = utcnow() - timedelta(seconds=10)
        await db.commit()

    resp = await _verify(client, "person@example.com", code)
    assert resp.status_code == 401


async def test_verify_unknown_email_no_code(client):
    resp = await _verify(client, "nobody@example.com", "123456")
    assert resp.status_code == 401


async def test_minted_token_authenticates_workspace_calls(jwt_client):
    # Create a workspace with the email-code token (AUTH_MODE=jwt).
    resp = await jwt_client.post(f"{API}/workspaces", json={"name": "Token WS"})
    assert resp.status_code == 201, resp.text
    workspace_id = resp.json()["id"]

    # No token -> 401 (proves jwt mode is actually enforced for this client).
    bare = AsyncClient(transport=ASGITransport(app=jwt_client._transport.app), base_url="http://test")
    # (Use a fresh unauthenticated client against the same app.)
    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as anon:
        denied = await anon.get(f"{API}/workspaces/{workspace_id}")
        assert denied.status_code == 401


async def test_link_invitation_flow_end_to_end(jwt_client, client):
    # Owner creates a workspace and generates its unique invite link.
    ws_resp = await jwt_client.post(f"{API}/workspaces", json={"name": "Acme"})
    assert ws_resp.status_code == 201, ws_resp.text
    ws_id = ws_resp.json()["id"]

    link_resp = await jwt_client.post(f"{API}/workspaces/{ws_id}/invitations/link")
    assert link_resp.status_code == 201, link_resp.text
    token = link_resp.json()["token"]
    assert token

    # Invitee requests a code bound to the invite, then verifies.
    code = (await _request_code(client, "newhire@example.com", invitation_token=token))["dev_code"]
    verify_resp = await _verify(client, "newhire@example.com", code)
    assert verify_resp.status_code == 200, verify_resp.text
    joined = verify_resp.json()["joined_workspace"]
    assert joined is not None
    assert joined["id"] == ws_id
    assert joined["role"] == "member"

    # The invitee's token can now see the workspace.
    invitee_token = verify_resp.json()["access_token"]
    async with AsyncClient(
        transport=ASGITransport(app=jwt_client._transport.app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {invitee_token}"},
    ) as invitee:
        listed = await invitee.get(f"{API}/workspaces")
        assert listed.status_code == 200
        assert any(w["id"] == ws_id for w in listed.json())


async def test_regenerating_link_revokes_previous(jwt_client):
    ws_resp = await jwt_client.post(f"{API}/workspaces", json={"name": "Beta"})
    ws_id = ws_resp.json()["id"]

    first = await jwt_client.post(f"{API}/workspaces/{ws_id}/invitations/link")
    second = await jwt_client.post(f"{API}/workspaces/{ws_id}/invitations/link")
    assert first.status_code == 201 and second.status_code == 201
    assert first.json()["token"] != second.json()["token"]

    # Old token no longer accepts.
    stale = await jwt_client.post(
        f"{API}/workspaces/accept-invitation", json={"token": first.json()["token"]}
    )
    assert stale.status_code == 404


async def test_link_invitation_requires_manager(jwt_client, client):
    # A plain (non-member) email-code user cannot mint links for someone else's WS.
    ws_resp = await jwt_client.post(f"{API}/workspaces", json={"name": "Gamma"})
    ws_id = ws_resp.json()["id"]

    code = (await _request_code(client, "outsider@example.com"))["dev_code"]
    outsider = await _verify(client, "outsider@example.com", code)
    outsider_token = outsider.json()["access_token"]

    from app.main import app

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {outsider_token}"},
    ) as oc:
        resp = await oc.post(f"{API}/workspaces/{ws_id}/invitations/link")
        assert resp.status_code in (403, 404)  # non-member: forbidden/not found per permissions module

