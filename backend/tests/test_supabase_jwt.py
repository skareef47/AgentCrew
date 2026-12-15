"""Supabase-style JWT verification (ES256 + legacy RS256) via JWKS.

Keys are generated in-test, published as a fake JWKS, and the JWKS HTTP fetch
is monkeypatched — no network, no Supabase project needed. The identity
dependency must resolve the Supabase `sub` (auth user UUID) to the internal
user by external_id, require a valid signature/issuer/audience/expiry, and
reject tampered or expired tokens. Workspace authorization stays enforced.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from httpx import ASGITransport, AsyncClient
from jose import jwt
from jose.backends import ECKey, RSAKey

from app.core.config import get_settings

API = "/api/v1"
ISSUER = "https://testproj.supabase.co/auth/v1"


# ---------------- key material ----------------

def _ec_jwk():
    priv = ec.generate_private_key(ec.SECP256R1())
    pub = priv.public_key()
    nums = pub.public_numbers()
    jwk = ECKey({"kty": "EC", "crv": "P-256", "x": _b64u(nums.x), "y": _b64u(nums.y)}, "ES256").to_dict()
    jwk.update({"kid": "ec-key-1", "use": "sig", "alg": "ES256"})
    return priv, jwk


def _rsa_jwk():
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = RSAKey(priv.public_key().public_numbers(), "RS256").to_dict() if False else None
    from cryptography.hazmat.primitives import serialization

    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()
    jwk = RSAKey(pub_pem, "RS256").to_dict()
    jwk.update({"kid": "rsa-key-1", "use": "sig", "alg": "RS256"})
    return priv, jwk


def _b64u(n: int) -> str:
    import base64

    raw = n.to_bytes(32, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _sign_es256(priv, claims: dict, kid="ec-key-1") -> str:
    from jose.utils import base64url_encode

    header = {"alg": "ES256", "typ": "JWT", "kid": kid}
    def enc(obj):
        import json as _json
        return base64url_encode(_json.dumps(obj, separators=(",", ":")).encode()).decode()
    signing_input = f"{enc(header)}.{enc(claims)}"
    r, s = None, None
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import utils

    der = priv.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256()))
    r, s = utils.decode_dss_signature(der)
    sig_raw = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return signing_input + "." + base64url_encode(sig_raw).decode()


def _claims(sub=None, exp_minutes=60, **over):
    now = datetime.now(timezone.utc)
    claims = {
        "sub": sub or str(uuid.uuid4()),
        "email": "magic@example.com",
        "user_metadata": {"name": "Magic User"},
        "aud": "authenticated",
        "iss": ISSUER,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=exp_minutes)).timestamp()),
        "role": "authenticated",
    }
    claims.update(over)
    return claims


@pytest.fixture()
def jwks_env(monkeypatch):
    """Point the app at JWKS mode with an in-test JWKS document."""
    ec_priv, ec_jwk = _ec_jwk()
    rsa_priv, rsa_jwk = _rsa_jwk()
    jwks = {"keys": [ec_jwk, rsa_jwk]}

    s = get_settings()
    monkeypatch.setattr(s, "auth_mode", "jwt")
    monkeypatch.setattr(s, "auth_jwks_url", "https://testproj.supabase.co/auth/v1/.well-known/jwks.json")
    monkeypatch.setattr(s, "auth_issuer", ISSUER)
    monkeypatch.setattr(s, "auth_audience", "authenticated")
    monkeypatch.setattr(s, "auth_secret", "")

    import app.security.token as token_module

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return jwks

    monkeypatch.setattr(token_module.httpx, "get", lambda url, timeout=10: _Resp())

    return {"ec_priv": ec_priv, "rsa_priv": rsa_priv, "ec_jwk": ec_jwk, "rsa_jwk": rsa_jwk}


@pytest_asyncio.fixture
async def supabase_client(db_engine, monkeypatch, jwks_env):
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from app.database.session import get_db
    from app.main import app

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)

    async def override_get_db():
        async with factory() as session:
            yield session

    import app.database.session as session_module

    monkeypatch.setattr(session_module, "async_session_factory", factory)
    app.dependency_overrides[get_db] = override_get_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac, jwks_env
    app.dependency_overrides.clear()


def _headers(token: str):
    return {"Authorization": f"Bearer {token}"}


async def test_supabase_es256_token_authenticates(supabase_client):
    client, env = supabase_client
    sub = str(uuid.uuid4())
    token = _sign_es256(env["ec_priv"], _claims(sub=sub))

    resp = await client.get(f"{API}/workspaces", headers=_headers(token))
    assert resp.status_code == 200, resp.text  # new user -> empty list

    # Signing in again with the same sub resolves to the SAME internal user.
    token2 = _sign_es256(env["ec_priv"], _claims(sub=sub))
    created = await client.post(
        f"{API}/workspaces", json={"name": "Magic WS"}, headers=_headers(token2)
    )
    assert created.status_code == 201, created.text


async def test_legacy_rs256_token_authenticates(supabase_client):
    client, env = supabase_client
    from cryptography.hazmat.primitives import serialization

    pem = env["rsa_priv"].private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    sub = str(uuid.uuid4())
    token = jwt.encode(
        _claims(sub=sub), pem, algorithm="RS256", headers={"kid": "rsa-key-1"}
    )
    resp = await client.get(f"{API}/workspaces", headers=_headers(token))
    assert resp.status_code == 200, resp.text


async def test_tampered_signature_rejected(supabase_client):
    client, env = supabase_client
    token = _sign_es256(env["ec_priv"], _claims())
    tampered = token[:-3] + ("abc" if not token.endswith("abc") else "xyz")
    resp = await client.get(f"{API}/workspaces", headers=_headers(tampered))
    assert resp.status_code == 401


async def test_expired_token_rejected(supabase_client):
    client, env = supabase_client
    token = _sign_es256(env["ec_priv"], _claims(exp_minutes=-5))
    resp = await client.get(f"{API}/workspaces", headers=_headers(token))
    assert resp.status_code == 401


async def test_wrong_issuer_and_audience_rejected(supabase_client):
    client, env = supabase_client
    bad_iss = _sign_es256(env["ec_priv"], _claims(iss="https://evil.example/auth/v1"))
    resp = await client.get(f"{API}/workspaces", headers=_headers(bad_iss))
    assert resp.status_code == 401

    bad_aud = _sign_es256(env["ec_priv"], _claims(aud="anon"))
    resp = await client.get(f"{API}/workspaces", headers=_headers(bad_aud))
    assert resp.status_code == 401


async def test_unknown_kid_rejected(supabase_client):
    client, env = supabase_client
    token = _sign_es256(env["ec_priv"], _claims(), kid="no-such-key")
    resp = await client.get(f"{API}/workspaces", headers=_headers(token))
    assert resp.status_code == 401


async def test_workspace_authorization_still_enforced(supabase_client):
    """A valid Supabase token gives no access to someone else's workspace."""
    client, env = supabase_client
    owner_sub = str(uuid.uuid4())
    owner_token = _sign_es256(env["ec_priv"], _claims(sub=owner_sub))
    created = await client.post(
        f"{API}/workspaces", json={"name": "Private WS"}, headers=_headers(owner_token)
    )
    assert created.status_code == 201, created.text
    ws_id = created.json()["id"]

    intruder_token = _sign_es256(
        env["ec_priv"], _claims(sub=str(uuid.uuid4()), email="intruder@example.com")
    )
    resp = await client.get(f"{API}/workspaces/{ws_id}", headers=_headers(intruder_token))
    assert resp.status_code in (403, 404)


async def test_no_token_rejected(supabase_client):
    client, _env = supabase_client
    resp = await client.get(f"{API}/workspaces")
    assert resp.status_code == 401
