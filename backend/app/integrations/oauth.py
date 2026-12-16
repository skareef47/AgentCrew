"""OAuth 2.0 authorization-code flow (Phase 7).

Implements the real authorization-code grant with PKCE (S256) where the
provider supports it. This module only talks to the provider's token
endpoint; it never invents a token, and a failed exchange returns the
provider's own error message.

Refresh is implemented for providers that issue refresh tokens. Providers
whose tokens do not expire (GitHub OAuth apps) report `supports_refresh=False`
and refreshing them is an explicit error rather than a silent no-op.
"""
from __future__ import annotations

import base64
import hashlib
import secrets
import time
import uuid
from dataclasses import dataclass, field
from urllib.parse import urlencode

import httpx

from app.core.config import get_settings
from app.integrations.registry import (
    Provider,
    basic_auth,
    client_credentials,
    redirect_uri,
    scope_string,
)


class OAuthError(Exception):
    """A real provider error, carrying the provider's own message."""


@dataclass
class TokenSet:
    access_token: str
    token_type: str = "Bearer"
    refresh_token: str = ""
    expires_in: int | None = None
    scope: str = ""
    raw: dict = field(default_factory=dict)

    @property
    def expires_at(self) -> float | None:
        if not self.expires_in:
            return None
        return time.time() + int(self.expires_in)


def new_state() -> str:
    return secrets.token_urlsafe(32)


def new_pkce_pair() -> tuple[str, str]:
    """Return (verifier, S256 challenge)."""
    verifier = secrets.token_urlsafe(64)[:96]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def authorization_url(
    provider: Provider,
    *,
    state: str,
    code_challenge: str = "",
    extra_params: dict | None = None,
) -> str:
    client_id, _ = client_credentials(provider)
    if not client_id:
        raise OAuthError(
            f"{provider.name} OAuth is not configured on this server "
            f"(client id missing)."
        )
    params: dict[str, str] = {
        "client_id": client_id,
        "redirect_uri": redirect_uri(provider),
        "response_type": "code",
        "state": state,
    }
    scopes = scope_string(provider)
    if scopes:
        params["scope"] = scopes
    if provider.supports_pkce and code_challenge:
        params["code_challenge"] = code_challenge
        params["code_challenge_method"] = "S256"
    for key, value in provider.authorize_params.items():
        params.setdefault(key, value)
    for key, value in (extra_params or {}).items():
        params[key] = value
    return f"{provider.effective_authorize_url}?{urlencode(params)}"


def _token_payload_error(provider: Provider, status: int, data: dict) -> OAuthError:
    detail = (
        data.get("error_description")
        or data.get("error")
        or data.get("message")
        or data.get("raw")
        or data
    )
    return OAuthError(f"{provider.name} rejected the token request (HTTP {status}): {detail}")


def _parse_tokens(provider: Provider, data: dict, config: dict | None = None) -> TokenSet:
    # Slack wraps its payload in {ok, access_token, ...}; the rest are flat.
    if provider.slug == "slack" and not data.get("ok", True):
        raise OAuthError(f"Slack rejected the token request: {data.get('error', data)}")
    access = data.get("access_token") or data.get("accessToken") or ""
    if not access:
        raise OAuthError(f"{provider.name} returned no access token: {data}")
    expires = data.get("expires_in")
    try:
        expires_in = int(expires) if expires is not None else None
    except (TypeError, ValueError):
        expires_in = None
    return TokenSet(
        access_token=access,
        token_type=data.get("token_type", "Bearer"),
        refresh_token=data.get("refresh_token", "") or "",
        expires_in=expires_in,
        scope=data.get("scope", "") or "",
        raw=data,
    )


async def exchange_code(
    provider: Provider,
    code: str,
    *,
    code_verifier: str = "",
) -> tuple[TokenSet, dict]:
    """Exchange an authorization code for real tokens. Returns (tokens, extra config)."""
    client_id, client_secret = client_credentials(provider)
    if not client_id or not client_secret:
        raise OAuthError(f"{provider.name} OAuth is not configured on this server.")

    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri(provider),
    }
    headers = {"Accept": "application/json"}
    if provider.token_auth_style == "basic":
        headers["Authorization"] = basic_auth(client_id, client_secret)
    else:
        form["client_id"] = client_id
        form["client_secret"] = client_secret
    if provider.supports_pkce and code_verifier:
        form["code_verifier"] = code_verifier

    timeout = get_settings().integration_oauth_timeout_seconds
    async with httpx.AsyncClient(timeout=timeout, transport=_oauth_transport) as client:
        try:
            response = await client.post(provider.effective_token_url, data=form, headers=headers)
        except httpx.HTTPError as exc:
            raise OAuthError(f"Could not reach {provider.name} token endpoint: {exc}") from exc
    try:
        data = response.json()
    except ValueError:
        raise OAuthError(
            f"{provider.name} returned a non-JSON token response (HTTP {response.status_code})"
        ) from None
    if response.status_code >= 400:
        raise _token_payload_error(provider, response.status_code, data)

    tokens = _parse_tokens(provider, data)

    # Salesforce returns instance_url alongside the token; it is not secret
    # but every later API call needs it.
    extra: dict = {}
    if provider.slug == "salesforce" and data.get("instance_url"):
        extra["instance_url"] = data["instance_url"]
    # Atlassian: discover the site the token can reach.
    if provider.slug in ("jira", "confluence"):
        site = await discover_atlassian_site(tokens.access_token)
        if site:
            extra.update(site)
    return tokens, extra


async def refresh_access_token(provider: Provider, refresh_token: str) -> TokenSet:
    if not provider.supports_refresh:
        raise OAuthError(
            f"{provider.name} does not issue refresh tokens; reconnect to renew access."
        )
    if not refresh_token:
        raise OAuthError(f"No refresh token stored for {provider.name}; reconnect the integration.")
    client_id, client_secret = client_credentials(provider)
    if not client_id or not client_secret:
        raise OAuthError(f"{provider.name} OAuth is not configured on this server.")

    form = {"grant_type": "refresh_token", "refresh_token": refresh_token}
    headers = {"Accept": "application/json"}
    if provider.token_auth_style == "basic":
        headers["Authorization"] = basic_auth(client_id, client_secret)
    else:
        form["client_id"] = client_id
        form["client_secret"] = client_secret

    timeout = get_settings().integration_oauth_timeout_seconds
    async with httpx.AsyncClient(timeout=timeout, transport=_oauth_transport) as client:
        try:
            response = await client.post(provider.effective_token_url, data=form, headers=headers)
        except httpx.HTTPError as exc:
            raise OAuthError(f"Could not reach {provider.name} token endpoint: {exc}") from exc
    try:
        data = response.json()
    except ValueError:
        raise OAuthError(
            f"{provider.name} returned a non-JSON refresh response (HTTP {response.status_code})"
        ) from None
    if response.status_code >= 400:
        raise _token_payload_error(provider, response.status_code, data)

    tokens = _parse_tokens(provider, data)
    # Providers that rotate refresh tokens return a new one; keep the old
    # value when they do not, so a refresh never destroys future access.
    if not tokens.refresh_token:
        tokens.refresh_token = refresh_token
    return tokens


async def discover_atlassian_site(access_token: str) -> dict:
    timeout = get_settings().integration_probe_timeout_seconds
    async with httpx.AsyncClient(timeout=timeout, transport=_oauth_transport) as client:
        try:
            response = await client.get(
                "https://api.atlassian.com/oauth/token/accessible-resources",
                headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
            )
        except httpx.HTTPError:
            return {}
    if response.status_code >= 400:
        return {}
    try:
        resources = response.json()
    except ValueError:
        return {}
    if not isinstance(resources, list) or not resources:
        return {}
    first = resources[0]
    return {"cloud_id": first.get("id", ""), "site_url": first.get("url", "")}


def state_expiry() -> "object":
    from datetime import datetime, timedelta, timezone

    return datetime.now(timezone.utc) + timedelta(
        seconds=get_settings().integration_oauth_state_ttl_seconds
    )


def new_state_id() -> str:
    return uuid.uuid4().hex + secrets.token_hex(8)


# Test seam (see registry.set_probe_transport): replaces the network only.
_oauth_transport: httpx.AsyncBaseTransport | None = None


def set_oauth_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    global _oauth_transport
    _oauth_transport = transport
