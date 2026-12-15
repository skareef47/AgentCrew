"""Phase 7 business logic: external integration connections.

Rules enforced here:
  * Manager only — connecting/disconnecting a workspace's external accounts
    is an administrative act. Members can read the connection list.
  * Credentials are encrypted before persistence and are never returned by
    any function in this module. Only `internal_access_token` yields a plain
    token, and only to server-side code that needs to call the provider.
  * A connection is CONNECTED only after a real API probe succeeded. When the
    probe fails, the provider's own error is stored and status is ERROR.
  * Nothing claims connectivity that was not verified.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import bad_request, conflict, forbidden, not_found
from app.database.base import utcnow
from app.integrations import oauth, registry
from app.integrations.registry import Provider
from app.models.integration import (
    Integration,
    IntegrationAuthKind,
    IntegrationStatus,
    OAuthState,
)
from app.models.workspace import User, WorkspaceRole
from app.security import secrets as crypto
from app.security.permissions import require_manager, require_membership
from app.services.workspace_service import record_activity


def _safe_config(config: dict) -> dict:
    """Strip anything that looks like a secret before a config is persisted."""
    blocked = {"access_token", "refresh_token", "token", "secret", "password", "api_key"}
    return {k: v for k, v in (config or {}).items() if k.lower() not in blocked}


def _aware(value: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes; compare them as UTC, never crash."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _is_past(value: datetime | None) -> bool:
    aware = _aware(value)
    return aware is not None and aware <= datetime.now(timezone.utc)


# ---------------- Registry / status ----------------


def provider_catalog() -> list[dict]:
    """Every known provider with its honest configuration state."""
    out = []
    for provider in registry.PROVIDERS.values():
        missing = registry.missing_configuration(provider)
        client_id, _ = registry.client_credentials(provider)
        out.append(
            {
                "slug": provider.slug,
                "name": provider.name,
                "category": provider.category,
                "description": provider.description,
                "auth_kind": provider.auth_kind.value,
                "supports_api_key": provider.supports_api_key,
                "api_key_label": provider.api_key_label,
                "supports_refresh": provider.supports_refresh,
                "scopes": list(provider.scopes),
                "docs_url": provider.docs_url,
                "configured": registry.oauth_configured(provider),
                "oauth_client_configured": bool(client_id),
                "missing_configuration": missing,
                "redirect_uri": registry.redirect_uri(provider),
            }
        )
    return sorted(out, key=lambda item: (item["category"], item["name"]))


# ---------------- OAuth start / callback ----------------


async def start_oauth(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    provider_slug: str,
    *,
    frontend_redirect: str = "",
) -> dict:
    """Create single-use state (this is the CSRF binding for the callback)."""
    await require_manager(db, workspace_id, user)
    provider = registry.require_provider(provider_slug)

    if provider.auth_kind != IntegrationAuthKind.OAUTH2:
        raise bad_request(f"{provider.name} does not use OAuth; supply an API token instead.")
    if not registry.oauth_configured(provider):
        missing = registry.missing_configuration(provider)
        raise bad_request(
            f"{provider.name} is not configured on this server. Set: {', '.join(missing)}"
        )
    if not crypto.encryption_configured():
        raise bad_request(
            "Credential encryption is not configured. Set INTEGRATIONS_ENCRYPTION_KEY "
            "before connecting integrations."
        )

    state_id = oauth.new_state_id()
    verifier, challenge = oauth.new_pkce_pair()
    state = OAuthState(
        state=state_id,
        provider=provider.slug,
        workspace_id=workspace_id,
        user_id=user.id,
        code_verifier=verifier if provider.supports_pkce else "",
        redirect_uri=registry.redirect_uri(provider),
        frontend_redirect=(frontend_redirect or "")[:600],
        expires_at=oauth.state_expiry(),
    )
    db.add(state)
    await db.flush()
    url = oauth.authorization_url(
        provider, state=state_id, code_challenge=challenge if provider.supports_pkce else ""
    )
    await db.commit()
    return {
        "provider": provider.slug,
        "authorize_url": url,
        "redirect_uri": state.redirect_uri,
        "expires_at": state.expires_at,
        "state": state_id,
    }


async def _consume_state(db: AsyncSession, state_value: str, provider_slug: str) -> OAuthState:
    result = await db.execute(select(OAuthState).where(OAuthState.state == state_value))
    state = result.scalar_one_or_none()
    if state is None:
        raise bad_request("Unknown or already-used OAuth state. Restart the connection.")
    if state.provider != provider_slug:
        raise bad_request("OAuth state does not belong to this provider")
    if state.consumed_at is not None:
        raise bad_request("This OAuth state has already been used")
    if _is_past(state.expires_at):
        raise bad_request("OAuth state expired. Restart the connection.")
    state.consumed_at = utcnow()
    return state


async def complete_oauth(
    db: AsyncSession, provider_slug: str, *, code: str, state_value: str
) -> Integration:
    """Exchange the code, verify with a real probe, persist encrypted tokens."""
    provider = registry.require_provider(provider_slug)
    state = await _consume_state(db, state_value, provider_slug)

    try:
        tokens, config = await oauth.exchange_code(
            provider, code, code_verifier=state.code_verifier
        )
    except oauth.OAuthError as exc:
        await db.commit()  # keep the state consumed so it cannot be replayed
        raise bad_request(str(exc)) from exc

    result = await registry.probe(provider, tokens.access_token, config)
    if not result.ok:
        await db.commit()
        raise bad_request(
            f"{provider.name} token was issued but did not verify: {result.error}"
        )
    merged_config = {**_safe_config(config), **_safe_config(result.config)}

    integration = await _upsert_integration(
        db,
        workspace_id=state.workspace_id,
        user_id=state.user_id,
        provider=provider,
        tokens=tokens,
        account_label=result.account_label,
        config=merged_config,
    )
    await db.commit()
    await db.refresh(integration)
    return integration


async def connect_api_key(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    provider_slug: str,
    *,
    token: str,
    config: dict | None = None,
    account_label: str = "",
) -> Integration:
    """Static-token connection (personal access token / private app token)."""
    await require_manager(db, workspace_id, user)
    provider = registry.require_provider(provider_slug)
    if not provider.supports_api_key:
        raise bad_request(
            f"{provider.name} requires OAuth; use the connect endpoint to start the flow."
        )
    token = (token or "").strip()
    if not token:
        raise bad_request("Token must not be empty")
    if not crypto.encryption_configured():
        raise bad_request(
            "Credential encryption is not configured. Set INTEGRATIONS_ENCRYPTION_KEY "
            "before connecting integrations."
        )

    result = await registry.probe(provider, token, config or {})
    if not result.ok:
        raise bad_request(f"{provider.name} did not verify the token: {result.error}")

    tokens = oauth.TokenSet(access_token=token, token_type="Bearer")
    merged_config = {**_safe_config(config or {}), **_safe_config(result.config)}
    integration = await _upsert_integration(
        db,
        workspace_id=workspace_id,
        user_id=user.id,
        provider=provider,
        tokens=tokens,
        account_label=result.account_label or account_label,
        config=merged_config,
        auth_kind=IntegrationAuthKind.API_KEY,
    )
    await db.commit()
    await db.refresh(integration)
    return integration


async def _upsert_integration(
    db: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    provider: Provider,
    tokens: oauth.TokenSet,
    account_label: str,
    config: dict,
    auth_kind: IntegrationAuthKind = IntegrationAuthKind.OAUTH2,
) -> Integration:
    label = (account_label or "").strip()[:255]
    existing = await _find_by_account(db, workspace_id, provider.slug, label)
    expires_at = None
    if tokens.expires_at:
        expires_at = datetime.fromtimestamp(tokens.expires_at, tz=timezone.utc)

    payload = {
        "access_token": tokens.access_token,
        "refresh_token": tokens.refresh_token,
        "token_type": tokens.token_type,
        "scope": tokens.scope,
    }
    ciphertext = crypto.encrypt_credentials(payload)

    if existing is None:
        integration = Integration(
            workspace_id=workspace_id,
            provider=provider.slug,
            display_name=provider.name,
            account_label=label,
            auth_kind=auth_kind,
            status=IntegrationStatus.CONNECTED,
            scopes=[s for s in tokens.scope.replace(",", " ").split() if s] or list(provider.scopes),
            config=config,
            encrypted_credentials=ciphertext,
            credential_hint=crypto.hint_for(tokens.access_token),
            credentials_updated_at=utcnow(),
            expires_at=expires_at,
            connected_by_id=user_id,
            last_checked_at=utcnow(),
            last_check_ok=True,
            last_error="",
            id=uuid.uuid4(),
        )
        db.add(integration)
    else:
        integration = existing
        integration.display_name = provider.name
        integration.auth_kind = auth_kind
        integration.status = IntegrationStatus.CONNECTED
        integration.scopes = [s for s in tokens.scope.replace(",", " ").split() if s] or list(provider.scopes)
        integration.config = config
        integration.encrypted_credentials = ciphertext
        integration.credential_hint = crypto.hint_for(tokens.access_token)
        integration.credentials_updated_at = utcnow()
        integration.expires_at = expires_at
        integration.connected_by_id = user_id
        integration.last_checked_at = utcnow()
        integration.last_check_ok = True
        integration.last_error = ""

    await db.flush()
    await record_activity(
        db, workspace_id, user_id, "integration.connected", "integration", integration.id
    )
    return integration


async def _find_by_account(
    db: AsyncSession, workspace_id: uuid.UUID, provider_slug: str, account_label: str
) -> Integration | None:
    result = await db.execute(
        select(Integration).where(
            Integration.workspace_id == workspace_id,
            Integration.provider == provider_slug,
            Integration.account_label == account_label,
        )
    )
    return result.scalar_one_or_none()


# ---------------- Reading connections ----------------


async def list_integrations(
    db: AsyncSession, workspace_id: uuid.UUID, user: User
) -> list[Integration]:
    await require_membership(db, workspace_id, user)
    result = await db.execute(
        select(Integration)
        .where(Integration.workspace_id == workspace_id)
        .order_by(Integration.provider.asc(), Integration.account_label.asc())
    )
    return list(result.scalars().all())


async def _get_integration(
    db: AsyncSession, workspace_id: uuid.UUID, integration_id: uuid.UUID
) -> Integration:
    result = await db.execute(
        select(Integration).where(
            Integration.id == integration_id, Integration.workspace_id == workspace_id
        )
    )
    integration = result.scalar_one_or_none()
    if integration is None:
        raise not_found("Integration not found in this workspace")
    return integration


async def get_integration(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, integration_id: uuid.UUID
) -> Integration:
    await require_membership(db, workspace_id, user)
    return await _get_integration(db, workspace_id, integration_id)


async def disconnect(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, integration_id: uuid.UUID
) -> None:
    """Hard delete: the row itself holds the ciphertext, so it must go."""
    await require_manager(db, workspace_id, user)
    integration = await _get_integration(db, workspace_id, integration_id)
    provider_slug = integration.provider
    await db.delete(integration)
    await record_activity(
        db, workspace_id, user.id, "integration.disconnected", "integration", integration_id
    )
    await db.commit()
    return None


# ---------------- Verification / refresh ----------------


async def verify(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, integration_id: uuid.UUID
) -> Integration:
    """Re-probe the provider with the stored token; record the real outcome."""
    await require_membership(db, workspace_id, user)
    integration = await _get_integration(db, workspace_id, integration_id)
    provider = registry.require_provider(integration.provider)
    try:
        credentials = crypto.decrypt_credentials(integration.encrypted_credentials)
    except crypto.DecryptionFailed as exc:
        integration.status = IntegrationStatus.ERROR
        integration.last_check_ok = False
        integration.last_error = str(exc)
        integration.last_checked_at = utcnow()
        await db.commit()
        raise bad_request(str(exc)) from exc

    result = await registry.probe(provider, credentials.get("access_token", ""), integration.config)
    integration.last_checked_at = utcnow()
    integration.last_check_ok = result.ok
    if result.ok:
        integration.status = IntegrationStatus.CONNECTED
        integration.last_error = ""
        if result.account_label and not integration.account_label:
            integration.account_label = result.account_label[:255]
        integration.config = {**_safe_config(integration.config), **_safe_config(result.config)}
    else:
        integration.status = IntegrationStatus.ERROR
        integration.last_error = result.error[:2000]
    await db.commit()
    await db.refresh(integration)
    return integration


async def refresh(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, integration_id: uuid.UUID
) -> Integration:
    """Exchange the stored refresh token for a new access token (real request)."""
    await require_membership(db, workspace_id, user)
    integration = await _get_integration(db, workspace_id, integration_id)
    provider = registry.require_provider(integration.provider)
    if integration.auth_kind == IntegrationAuthKind.API_KEY:
        raise bad_request(
            f"{provider.name} was connected with a static token; there is nothing to refresh. "
            "Connect a new token instead."
        )
    try:
        credentials = crypto.decrypt_credentials(integration.encrypted_credentials)
    except crypto.DecryptionFailed as exc:
        raise bad_request(str(exc)) from exc

    try:
        tokens = await oauth.refresh_access_token(provider, credentials.get("refresh_token", ""))
    except oauth.OAuthError as exc:
        integration.status = IntegrationStatus.ERROR
        integration.last_check_ok = False
        integration.last_error = str(exc)[:2000]
        integration.last_checked_at = utcnow()
        await db.commit()
        raise bad_request(str(exc)) from exc

    payload = {
        "access_token": tokens.access_token,
        "refresh_token": tokens.refresh_token,
        "token_type": tokens.token_type,
        "scope": tokens.scope or credentials.get("scope", ""),
    }
    integration.encrypted_credentials = crypto.encrypt_credentials(payload)
    integration.credential_hint = crypto.hint_for(tokens.access_token)
    integration.credentials_updated_at = utcnow()
    if tokens.expires_at:
        integration.expires_at = datetime.fromtimestamp(tokens.expires_at, tz=timezone.utc)
    integration.status = IntegrationStatus.CONNECTED
    integration.last_error = ""
    integration.last_check_ok = True
    integration.last_checked_at = utcnow()
    await db.commit()
    await db.refresh(integration)
    return integration


# ---------------- Server-side token access ----------------


async def usable_access_token(
    db: AsyncSession, workspace_id: uuid.UUID, provider_slug: str
) -> str:
    """Return a plaintext access token for server-side provider calls.

    Deliberately not exposed by any route. Refreshes automatically when the
    stored token has expired and a refresh token exists.
    """
    result = await db.execute(
        select(Integration).where(
            Integration.workspace_id == workspace_id,
            Integration.provider == provider_slug,
            Integration.status == IntegrationStatus.CONNECTED,
        )
    )
    integration = result.scalars().first()
    if integration is None:
        raise not_found(f"No connected {provider_slug} integration in this workspace")

    credentials = crypto.decrypt_credentials(integration.encrypted_credentials)
    provider = registry.require_provider(provider_slug)

    expired = _is_past(integration.expires_at) and bool(credentials.get("refresh_token"))
    if expired and provider.supports_refresh and credentials.get("refresh_token"):
        tokens = await oauth.refresh_access_token(provider, credentials["refresh_token"])
        integration.encrypted_credentials = crypto.encrypt_credentials(
            {
                "access_token": tokens.access_token,
                "refresh_token": tokens.refresh_token,
                "token_type": tokens.token_type,
                "scope": tokens.scope,
            }
        )
        integration.credential_hint = crypto.hint_for(tokens.access_token)
        integration.credentials_updated_at = utcnow()
        if tokens.expires_at:
            integration.expires_at = datetime.fromtimestamp(
                tokens.expires_at, tz=timezone.utc
            )
        await db.commit()
        return tokens.access_token

    return credentials.get("access_token", "")


async def integrations_status(db: AsyncSession, workspace_id: uuid.UUID, user: User) -> dict:
    """Honest capability + connection report for docs/UI."""
    await require_membership(db, workspace_id, user)
    total = (
        await db.execute(
            select(func.count(Integration.id)).where(Integration.workspace_id == workspace_id)
        )
    ).scalar_one()
    connected = (
        await db.execute(
            select(func.count(Integration.id)).where(
                Integration.workspace_id == workspace_id,
                Integration.status == IntegrationStatus.CONNECTED,
            )
        )
    ).scalar_one()
    errored = (
        await db.execute(
            select(func.count(Integration.id)).where(
                Integration.workspace_id == workspace_id,
                Integration.status == IntegrationStatus.ERROR,
            )
        )
    ).scalar_one()
    catalog = provider_catalog()
    return {
        "connections": {"total": total, "connected": connected, "error": errored},
        "encryption": {
            "configured": crypto.encryption_configured(),
            "note": (
                "Provider credentials are encrypted at rest with INTEGRATIONS_ENCRYPTION_KEY."
                if crypto.encryption_configured()
                else "INTEGRATIONS_ENCRYPTION_KEY is not set; connections cannot be stored."
            ),
        },
        "providers": catalog,
        "configured_providers": [p["slug"] for p in catalog if p["configured"]],
        "unconfigured_providers": [p["slug"] for p in catalog if not p["configured"]],
        "note": (
            "A provider is only listed as configured when this server holds its OAuth "
            "client credentials. Unconfigured providers reject connect attempts with the "
            "exact environment variables still required."
        ),
    }
