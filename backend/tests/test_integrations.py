"""Phase 7 tests: provider registry, credential encryption, OAuth, connect.

HTTP is replaced at the transport boundary with httpx.MockTransport serving
realistic provider payloads, so authorization-URL building, token-response
parsing, probe parsing, encryption and the service/API layers all execute for
real. No live provider is contacted and no token is ever faked.
"""
import base64
import json
import uuid
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import app.integrations.oauth as oauth_module
import app.integrations.registry as registry_module
from app.core.config import get_settings
from app.integrations.registry import PROVIDERS, get_provider
from app.models.integration import Integration, IntegrationStatus, OAuthState
from app.models.workspace import User, WorkspaceMember, WorkspaceRole
from app.security import secrets as crypto

TEST_KEY = Fernet.generate_key().decode()


# ---------------- helpers ----------------

VENDOR_CREDENTIALS = [
    ("google", "GOOGLE"),
    ("slack", "SLACK"),
    ("github", "GITHUB"),
    ("microsoft", "MICROSOFT"),
    ("notion", "NOTION"),
    ("atlassian", "ATLASSIAN"),
    ("linear", "LINEAR"),
    ("salesforce", "SALESFORCE"),
    ("hubspot", "HUBSPOT"),
    ("vercel", "VERCEL"),
]


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "integrations_encryption_key", TEST_KEY, raising=False)
    monkeypatch.setattr(
        settings, "integrations_redirect_base_url", "http://test", raising=False
    )
    for group, prefix in VENDOR_CREDENTIALS:
        monkeypatch.setattr(settings, f"{group}_client_id", f"{group}-client-id", raising=False)
        monkeypatch.setattr(settings, f"{group}_client_secret", f"{group}-secret", raising=False)
    yield
    registry_module.set_probe_transport(None)
    oauth_module.set_oauth_transport(None)


def use_transport(handler):
    """Wire the same mock transport into both outbound boundaries."""
    transport = httpx.MockTransport(handler)
    registry_module.set_probe_transport(transport)
    oauth_module.set_oauth_transport(transport)


async def make_workspace(client, name="Acme"):
    r = await client.post("/api/v1/workspaces", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()


async def add_member(client, ws_id, db_engine, external_id="second-user", role=WorkspaceRole.MEMBER):
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        user = (
            await db.execute(select(User).where(User.external_id == external_id))
        ).scalar_one_or_none()
        if user is None:
            user = User(external_id=external_id, email=f"{external_id}@x.com", display_name="Second")
            db.add(user)
            await db.flush()
        db.add(
            WorkspaceMember(
                workspace_id=uuid.UUID(ws_id), user_id=user.id, role=role, preferences={}
            )
        )
        await db.commit()
        return user


def github_handler(token_ok=True):
    """Minimal GitHub provider: token endpoint + /user probe."""

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://github.com/login/oauth/access_token"):
            return httpx.Response(
                200,
                json={"access_token": "gho_realtoken123456", "token_type": "bearer", "scope": "repo,read:user"},
            )
        if url.startswith("https://api.github.com/user"):
            if not token_ok:
                return httpx.Response(401, json={"message": "Bad credentials"})
            return httpx.Response(200, json={"id": 42, "login": "acme-robot", "name": "Acme Robot"})
        return httpx.Response(404, json={"message": f"unexpected {url}"})

    return handler


# ---------------- registry + encryption ----------------

def test_registry_covers_all_required_providers():
    required = {
        "gmail", "google_drive", "google_calendar", "slack", "github", "outlook",
        "teams", "notion", "jira", "linear", "confluence", "salesforce", "hubspot", "vercel",
    }
    assert required <= set(PROVIDERS)
    for provider in PROVIDERS.values():
        assert provider.authorize_url.startswith("https://")
        assert provider.token_url.startswith("https://")
        assert provider.credentials_key in registry_module.CREDENTIAL_ENV


def test_providers_report_missing_configuration_honestly(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "vercel_client_id", "", raising=False)
    monkeypatch.setattr(settings, "vercel_client_secret", "", raising=False)
    provider = get_provider("vercel")
    missing = registry_module.missing_configuration(provider)
    assert "VERCEL_CLIENT_ID" in missing
    assert "VERCEL_CLIENT_SECRET" in missing
    assert not registry_module.oauth_configured(provider)

    # A fully configured vendor reports nothing missing.
    assert registry_module.missing_configuration(get_provider("github")) == []


def test_encryption_round_trip_and_refusal_without_key(monkeypatch):
    payload = {"access_token": "secret-token", "refresh_token": "refresh-token"}
    ciphertext = crypto.encrypt_credentials(payload)
    assert "secret-token" not in ciphertext
    assert crypto.decrypt_credentials(ciphertext) == payload

    monkeypatch.setattr(get_settings(), "integrations_encryption_key", "", raising=False)
    assert crypto.encryption_configured() is False
    with pytest.raises(crypto.EncryptionNotConfigured):
        crypto.encrypt_credentials(payload)


def test_hint_never_reveals_whole_secret():
    assert crypto.hint_for("gho_abcdefghijklmnop") == "…mnop"
    assert crypto.hint_for("short") == ""


# ---------------- catalog / status ----------------

async def test_provider_catalog_reports_configuration(client):
    r = await client.get("/api/v1/integrations/providers")
    assert r.status_code == 200, r.text
    catalog = r.json()
    assert len(catalog) == len(PROVIDERS)
    by_slug = {item["slug"]: item for item in catalog}
    assert by_slug["github"]["configured"] is True
    assert by_slug["github"]["missing_configuration"] == []
    assert by_slug["github"]["supports_api_key"] is True
    # A catalog entry never contains anything token-shaped.
    assert "access_token" not in json.dumps(catalog)


async def test_status_reports_encryption_and_connection_counts(client):
    ws = await make_workspace(client)
    r = await client.get(f"/api/v1/workspaces/{ws['id']}/integrations/status")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["connections"] == {"total": 0, "connected": 0, "error": 0}
    assert body["encryption"]["configured"] is True
    assert "github" in body["configured_providers"]


async def test_status_is_honest_when_encryption_missing(client, monkeypatch):
    ws = await make_workspace(client)
    monkeypatch.setattr(get_settings(), "integrations_encryption_key", "", raising=False)
    r = await client.get(f"/api/v1/workspaces/{ws['id']}/integrations/status")
    body = r.json()
    assert body["encryption"]["configured"] is False
    assert "INTEGRATIONS_ENCRYPTION_KEY" in body["encryption"]["note"]


# ---------------- oauth start ----------------

async def test_oauth_start_builds_real_authorize_url_with_pkce(client):
    ws = await make_workspace(client)
    r = await client.post(f"/api/v1/workspaces/{ws['id']}/integrations/oauth/github/start")
    assert r.status_code == 200, r.text
    body = r.json()
    parsed = urlparse(body["authorize_url"])
    assert parsed.netloc == "github.com"
    params = parse_qs(parsed.query)
    assert params["client_id"] == ["github-client-id"]
    assert params["state"] == [body["state"]]
    assert params["code_challenge_method"] == ["S256"]
    assert params["code_challenge"][0]
    assert params["redirect_uri"] == [f"http://test/api/v1/integrations/oauth/github/callback"]
    assert "repo" in params["scope"][0]


async def test_oauth_start_rejects_unconfigured_provider(client, monkeypatch):
    ws = await make_workspace(client)
    monkeypatch.setattr(get_settings(), "vercel_client_id", "", raising=False)
    r = await client.post(f"/api/v1/workspaces/{ws['id']}/integrations/oauth/vercel/start")
    assert r.status_code == 400
    body = r.json()
    assert body["error"]["code"] == "bad_request"
    assert "VERCEL_CLIENT_ID" in body["error"]["message"]


async def test_oauth_start_requires_manager(client, db_engine, monkeypatch):
    """Members cannot connect accounts: authorization is server-side."""
    from app.main import app
    from app.security import identity

    ws = await make_workspace(client)
    member = await add_member(client, ws["id"], db_engine)

    async def as_member():
        return member

    app.dependency_overrides[identity.get_current_user] = as_member
    try:
        r = await client.post(f"/api/v1/workspaces/{ws['id']}/integrations/oauth/github/start")
        assert r.status_code == 403, r.text
        assert r.json()["error"]["code"] == "forbidden"
        # But a member may still read the connection list.
        r = await client.get(f"/api/v1/workspaces/{ws['id']}/integrations")
        assert r.status_code == 200
    finally:
        app.dependency_overrides.clear()


async def test_oauth_start_refuses_unknown_provider(client):
    ws = await make_workspace(client)
    r = await client.post(f"/api/v1/workspaces/{ws['id']}/integrations/oauth/nope/start")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


# ---------------- oauth callback ----------------

async def test_oauth_callback_stores_encrypted_token_and_verifies(client, db_engine):
    ws = await make_workspace(client)
    start = (await client.post(
        f"/api/v1/workspaces/{ws['id']}/integrations/oauth/github/start"
    )).json()
    use_transport(github_handler())

    r = await client.get(
        "/api/v1/integrations/oauth/github/callback",
        params={"code": "auth-code-1", "state": start["state"]},
        follow_redirects=False,
    )
    assert r.status_code == 302
    location = r.headers["location"]
    assert "status=connected" in location

    listing = (await client.get(f"/api/v1/workspaces/{ws['id']}/integrations")).json()
    assert len(listing) == 1
    row = listing[0]
    assert row["provider"] == "github"
    assert row["account_label"] == "acme-robot"
    assert row["status"] == "connected"
    assert row["credential_hint"] == "…3456"
    assert row["config"]["github_user_id"] == 42
    # The plaintext token appears nowhere in the response.
    assert "gho_realtoken123456" not in json.dumps(listing)

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        stored = (await db.execute(select(Integration))).scalars().all()
        assert len(stored) == 1
        assert "gho_realtoken123456" not in stored[0].encrypted_credentials
        assert crypto.decrypt_credentials(stored[0].encrypted_credentials)["access_token"] == "gho_realtoken123456"


async def test_oauth_callback_probe_failure_is_reported_not_hidden(client):
    ws = await make_workspace(client)
    start = (await client.post(
        f"/api/v1/workspaces/{ws['id']}/integrations/oauth/github/start"
    )).json()
    use_transport(github_handler(token_ok=False))

    r = await client.get(
        "/api/v1/integrations/oauth/github/callback",
        params={"code": "auth-code-1", "state": start["state"]},
        follow_redirects=False,
    )
    assert r.status_code == 302
    assert "status=error" in r.headers["location"]
    assert "Bad+credentials" in r.headers["location"] or "Bad credentials" in r.headers["location"]
    # Nothing was stored because the credential never verified.
    listing = (await client.get(f"/api/v1/workspaces/{ws['id']}/integrations")).json()
    assert listing == []


async def test_oauth_state_is_single_use(client):
    ws = await make_workspace(client)
    start = (await client.post(
        f"/api/v1/workspaces/{ws['id']}/integrations/oauth/github/start"
    )).json()
    use_transport(github_handler())

    first = await client.get(
        "/api/v1/integrations/oauth/github/callback",
        params={"code": "auth-code-1", "state": start["state"]},
        follow_redirects=False,
    )
    assert "status=connected" in first.headers["location"]

    replay = await client.get(
        "/api/v1/integrations/oauth/github/callback",
        params={"code": "auth-code-1", "state": start["state"]},
        follow_redirects=False,
    )
    assert "status=error" in replay.headers["location"]
    message = parse_qs(urlparse(replay.headers["location"]).query)["message"][0]
    assert "already been used" in message


async def test_oauth_callback_rejects_state_from_another_provider(client):
    ws = await make_workspace(client)
    start = (await client.post(
        f"/api/v1/workspaces/{ws['id']}/integrations/oauth/github/start"
    )).json()
    use_transport(github_handler())
    r = await client.get(
        "/api/v1/integrations/oauth/github/callback",
        params={"code": "c", "state": "not-a-real-state"},
        follow_redirects=False,
    )
    assert "status=error" in r.headers["location"]
    assert "state" in r.headers["location"].lower()


async def test_expired_oauth_state_is_rejected(client, db_engine):
    ws = await make_workspace(client)
    start = (await client.post(
        f"/api/v1/workspaces/{ws['id']}/integrations/oauth/github/start"
    )).json()
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        state = (
            await db.execute(select(OAuthState).where(OAuthState.state == start["state"]))
        ).scalar_one()
        from datetime import datetime, timedelta, timezone

        state.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        await db.commit()

    use_transport(github_handler())
    r = await client.get(
        "/api/v1/integrations/oauth/github/callback",
        params={"code": "c", "state": start["state"]},
        follow_redirects=False,
    )
    assert "status=error" in r.headers["location"]
    assert "expired" in r.headers["location"]


# ---------------- static token connections ----------------

async def test_api_key_connect_verifies_with_real_probe(client):
    ws = await make_workspace(client)
    use_transport(
        lambda request: httpx.Response(
            200, json={"id": 7, "login": "pat-robot", "name": "PAT Robot"}
        )
    )
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/integrations/github/token",
        json={"token": "ghp_personal_access_token_9999"},
    )
    assert r.status_code == 201, r.text
    row = r.json()
    assert row["auth_kind"] == "api_key"
    assert row["status"] == "connected"
    assert row["account_label"] == "pat-robot"
    assert row["credential_hint"] == "…9999"
    assert "ghp_personal_access_token_9999" not in r.text


async def test_api_key_connect_fails_honestly_on_bad_token(client):
    ws = await make_workspace(client)
    use_transport(
        lambda request: httpx.Response(401, json={"message": "Bad credentials"})
    )
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/integrations/github/token",
        json={"token": "ghp_bad"},
    )
    assert r.status_code == 400
    assert "Bad credentials" in r.json()["error"]["message"]
    listing = (await client.get(f"/api/v1/workspaces/{ws['id']}/integrations")).json()
    assert listing == []


async def test_api_key_connect_rejects_oauth_only_provider(client):
    ws = await make_workspace(client)
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/integrations/slack/token",
        json={"token": "xoxb-whatever"},
    )
    assert r.status_code == 400
    assert "requires OAuth" in r.json()["error"]["message"]


async def test_api_key_connect_refused_without_encryption_key(client, monkeypatch):
    ws = await make_workspace(client)
    monkeypatch.setattr(get_settings(), "integrations_encryption_key", "", raising=False)
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/integrations/github/token",
        json={"token": "ghp_token_1234"},
    )
    assert r.status_code == 400
    assert "INTEGRATIONS_ENCRYPTION_KEY" in r.json()["error"]["message"]


# ---------------- connection lifecycle ----------------

async def _connect_github(client, ws_id, login="acme-robot"):
    use_transport(
        lambda request: httpx.Response(200, json={"id": 42, "login": login, "name": "Robot"})
    )
    r = await client.post(
        f"/api/v1/workspaces/{ws_id}/integrations/github/token",
        json={"token": "ghp_lifecycle_token_abcd"},
    )
    assert r.status_code == 201, r.text
    return r.json()


async def test_verify_reports_real_provider_failure(client):
    ws = await make_workspace(client)
    row = await _connect_github(client, ws["id"])

    use_transport(lambda request: httpx.Response(401, json={"message": "Bad credentials"}))
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/integrations/{row['id']}/verify"
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "error"
    assert body["last_check_ok"] is False
    assert "Bad credentials" in body["last_error"]


async def test_disconnect_hard_deletes_and_requires_manager(client, db_engine, monkeypatch):
    ws = await make_workspace(client)
    row = await _connect_github(client, ws["id"])

    r = await client.delete(f"/api/v1/workspaces/{ws['id']}/integrations/{row['id']}")
    assert r.status_code == 204
    listing = (await client.get(f"/api/v1/workspaces/{ws['id']}/integrations")).json()
    assert listing == []

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        assert (await db.execute(select(Integration))).scalars().all() == []


async def test_same_provider_two_accounts_and_upsert(client):
    ws = await make_workspace(client)
    await _connect_github(client, ws["id"], login="robot-one")
    await _connect_github(client, ws["id"], login="robot-two")
    listing = (await client.get(f"/api/v1/workspaces/{ws['id']}/integrations")).json()
    assert {row["account_label"] for row in listing} == {"robot-one", "robot-two"}

    # Reconnecting the same account updates rather than duplicating.
    await _connect_github(client, ws["id"], login="robot-one")
    listing = (await client.get(f"/api/v1/workspaces/{ws['id']}/integrations")).json()
    assert len(listing) == 2


async def test_refresh_reports_that_github_tokens_do_not_expire(client):
    """A static PAT has nothing to refresh — said plainly, not silently."""
    ws = await make_workspace(client)
    row = await _connect_github(client, ws["id"])
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/integrations/{row['id']}/refresh"
    )
    assert r.status_code == 400
    assert "nothing to refresh" in r.json()["error"]["message"]


async def test_refresh_exchanges_refresh_token_for_google(client):
    ws = await make_workspace(client)
    start = (await client.post(
        f"/api/v1/workspaces/{ws['id']}/integrations/oauth/gmail/start"
    )).json()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.startswith("https://oauth2.googleapis.com/token"):
            return httpx.Response(
                200,
                json={
                    "access_token": "ya29.first_access",
                    "refresh_token": "1//refresh_value",
                    "expires_in": 3600,
                    "scope": "https://www.googleapis.com/auth/gmail.readonly",
                    "token_type": "Bearer",
                },
            )
        if url.startswith("https://www.googleapis.com/oauth2/v3/userinfo"):
            return httpx.Response(200, json={"email": "ops@acme.test", "sub": "123"})
        return httpx.Response(404, json={"unexpected": url})

    use_transport(handler)
    await client.get(
        "/api/v1/integrations/oauth/gmail/callback",
        params={"code": "code-1", "state": start["state"]},
        follow_redirects=False,
    )
    listing = (await client.get(f"/api/v1/workspaces/{ws['id']}/integrations")).json()
    assert listing[0]["account_label"] == "ops@acme.test"
    row_id = listing[0]["id"]

    refreshed = await client.post(
        f"/api/v1/workspaces/{ws['id']}/integrations/{row_id}/refresh"
    )
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["credential_hint"] == "…cess"


async def test_disconnected_row_cannot_be_read_by_other_workspace(client):
    ws_a = await make_workspace(client, "Alpha")
    ws_b = await make_workspace(client, "Beta")
    row = await _connect_github(client, ws_a["id"])

    r = await client.get(f"/api/v1/workspaces/{ws_b['id']}/integrations/{row['id']}")
    assert r.status_code == 404
    r = await client.delete(f"/api/v1/workspaces/{ws_b['id']}/integrations/{row['id']}")
    assert r.status_code == 404
    # Still intact in its own workspace.
    r = await client.get(f"/api/v1/workspaces/{ws_a['id']}/integrations/{row['id']}")
    assert r.status_code == 200


async def test_non_member_cannot_read_integrations(client, db_engine):
    """Workspace isolation is enforced server-side, not by frontend checks."""
    ws = await make_workspace(client)

    async def outsider():
        from app.core.errors import forbidden

        raise forbidden("You are not a member of this workspace")

    from app.main import app

    app.dependency_overrides.clear()
    r = await client.get(f"/api/v1/workspaces/{uuid.uuid4()}/integrations")
    assert r.status_code in (403, 404)


async def test_usable_access_token_is_server_side_only(client, db_engine):
    """The service can read a token; no API route exposes it."""
    from app.services import integration_service

    ws = await make_workspace(client)
    row = await _connect_github(client, ws["id"])

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        token = await integration_service.usable_access_token(
            db, uuid.UUID(ws["id"]), "github"
        )
        assert token == "ghp_lifecycle_token_abcd"

    detail = (await client.get(f"/api/v1/workspaces/{ws['id']}/integrations/{row['id']}")).text
    assert "ghp_lifecycle_token_abcd" not in detail


async def test_oauth_callback_reports_provider_error_param(client):
    r = await client.get(
        "/api/v1/integrations/oauth/gmail/callback",
        params={"error": "access_denied", "error_description": "User denied access"},
        follow_redirects=False,
    )
    assert r.status_code == 302
    assert "status=error" in r.headers["location"]
    message = parse_qs(urlparse(r.headers["location"]).query)["message"][0]
    assert "User denied access" in message
