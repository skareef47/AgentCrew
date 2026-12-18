"""Push delivery to the mobile approval app.

Risky steps in AgentArena (sending an email, deleting data, spending money)
already stop at an AutomationApproval row and wait for a Manager. This module
delivers the notice of such a pending decision to that Manager's phone.

Providers:
  * EXPO    - one HTTPS endpoint for both Android (FCM) and iOS (APNs).
  * FCM     - Firebase Cloud Messaging HTTP v1 for a native app. Needs a
              service-account JSON file (path in settings, never in the repo)
              and exchanges it for a short-lived OAuth token at send time.
  * WEBHOOK - a plain HTTPS endpoint the workspace's own app listens on.

Nothing is faked: with no provider configured, or no device registered for the
Manager, delivery reports `skipped` with the reason. The notification text is
a short summary only - never a message body, prompt or credential.
"""
from __future__ import annotations

import json
import time
import urllib.parse
import uuid

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.notification import PushDevice, PushProvider

# Test seam: inject an httpx transport so request building and response
# parsing run against realistic provider payloads without the network.
_push_transport: httpx.AsyncBaseTransport | None = None


def set_push_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    global _push_transport
    _push_transport = transport


class PushNotConfigured(Exception):
    """The chosen provider has no usable credentials in this deployment."""


class PushDeliveryError(Exception):
    """The provider rejected the message (transient or permanent)."""


def _expo_messages(device: PushDevice, title: str, body: str, data: dict) -> list[dict]:
    return [{
        "to": device.token,
        "title": title,
        "body": body,
        "data": data,
        "sound": "default",
        "priority": "high",
        # Approvals matter: wake the app even if it was swiped away.
        "channelId": "approvals",
    }]


def _webhook_payload(device: PushDevice, title: str, body: str, data: dict) -> dict:
    return {
        "title": title,
        "body": body,
        "data": data,
        "device": {"platform": device.platform, "name": device.device_name},
        # Lets the app open the right screen and correlate the notice.
        "kind": data.get("kind", "approval"),
        "approval_id": data.get("approval_id"),
        "execution_id": data.get("execution_id"),
        "workspace_id": data.get("workspace_id"),
    }


# Module cache for the FCM OAuth token: {token, expires_at}.
_fcm_token_cache: dict = {}


async def _fcm_access_token(client: httpx.AsyncClient, settings) -> str:
    """Exchange the service-account JSON for an FCM access token."""
    cached = _fcm_token_cache.get("token")
    if cached and _fcm_token_cache.get("expires_at", 0) > time.time() + 60:
        return cached
    path = settings.fcm_service_account_file
    if not path:
        raise PushNotConfigured("FCM push is not configured (FCM_SERVICE_ACCOUNT_FILE is empty).")
    try:
        with open(path, encoding="utf-8") as handle:
            account = json.load(handle)
    except OSError as exc:
        raise PushNotConfigured(f"The FCM service account file could not be read: {exc}") from exc
    except ValueError as exc:
        raise PushNotConfigured(f"The FCM service account file is not valid JSON: {exc}") from exc

    now = int(time.time())
    header = {"alg": "RS256", "typ": "JWT"}
    claim = {
        "iss": account.get("client_email", ""),
        "scope": "https://www.googleapis.com/auth/firebase.messaging",
        "aud": "https://oauth2.googleapis.com/token",
        "iat": now,
        "exp": now + 3600,
    }
    try:
        import jwt
    except ImportError as exc:  # pragma: no cover - dependency is installed
        raise PushNotConfigured("PyJWT is required for FCM push.") from exc
    assertion = jwt.encode(claim, account.get("private_key", ""), algorithm="RS256", headers=header)
    response = await client.post(
        "https://oauth2.googleapis.com/token",
        data={
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion,
        },
    )
    if response.status_code >= 400:
        raise PushDeliveryError(f"FCM token exchange failed: HTTP {response.status_code}")
    payload = response.json()
    token = payload.get("access_token") or ""
    if not token:
        raise PushDeliveryError("FCM token exchange returned no access token.")
    _fcm_token_cache["token"] = token
    _fcm_token_cache["expires_at"] = time.time() + int(payload.get("expires_in") or 3600)
    return token


async def _send_expo(client: httpx.AsyncClient, devices: list[PushDevice], title: str, body: str, data: dict) -> int:
    settings = get_settings()
    messages: list[dict] = []
    for device in devices:
        messages.extend(_expo_messages(device, title, body, data))
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if settings.expo_access_token:
        headers["Authorization"] = f"Bearer {settings.expo_access_token}"
    response = await client.post(settings.expo_push_url, headers=headers, json=messages)
    if response.status_code >= 400:
        raise PushDeliveryError(f"Expo push HTTP {response.status_code}: {response.text[:200]}")
    # Expo reports per-message errors inside a 200 response.
    try:
        tickets = response.json().get("data") or []
    except ValueError:
        tickets = []
    delivered = 0
    for ticket in tickets:
        if isinstance(ticket, dict) and ticket.get("status") == "error":
            detail = (ticket.get("details") or {}).get("error")
            if detail == "DeviceNotRegistered":
                continue  # token is dead; delivery for it is not counted
            continue
        delivered += 1
    return delivered


async def _send_fcm(client: httpx.AsyncClient, devices: list[PushDevice], title: str, body: str, data: dict) -> int:
    settings = get_settings()
    project = settings.fcm_project_id
    if not project:
        raise PushNotConfigured("FCM push is not configured (FCM_PROJECT_ID is empty).")
    token = await _fcm_access_token(client, settings)
    url = f"https://fcm.googleapis.com/v1/projects/{project}/messages:send"
    delivered = 0
    for device in devices:
        message = {
            "message": {
                "token": device.token,
                "notification": {"title": title, "body": body},
                "data": {k: str(v) for k, v in data.items()},
                "android": {"priority": "HIGH"},
                "apns": {"payload": {"aps": {"sound": "default"}}},
            }
        }
        response = await client.post(url, headers={"Authorization": f"Bearer {token}"}, json=message)
        if response.status_code in (404, 400) and "UNREGISTERED" in response.text:
            continue  # dead token
        if response.status_code >= 400:
            raise PushDeliveryError(f"FCM push HTTP {response.status_code}: {response.text[:200]}")
        delivered += 1
    return delivered


async def _send_webhook(client: httpx.AsyncClient, devices: list[PushDevice], title: str, body: str, data: dict) -> int:
    delivered = 0
    for device in devices:
        response = await client.post(device.token, json=_webhook_payload(device, title, body, data))
        if response.status_code >= 400:
            raise PushDeliveryError(f"Webhook push HTTP {response.status_code}")
        delivered += 1
    return delivered


async def send_push(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    title: str,
    body: str,
    data: dict,
) -> dict:
    """Push to every active device of one user. Returns an honest report."""
    devices = list(
        (
            await db.execute(
                select(PushDevice).where(
                    PushDevice.workspace_id == workspace_id,
                    PushDevice.user_id == user_id,
                    PushDevice.is_active.is_(True),
                )
            )
        ).scalars().all()
    )
    if not devices:
        return {"status": "skipped", "reason": "no device registered", "delivered": 0}

    settings = get_settings()
    by_provider: dict[PushProvider, list[PushDevice]] = {}
    for device in devices:
        by_provider.setdefault(device.provider, []).append(device)

    delivered = 0
    errors: list[str] = []
    skipped: list[str] = []
    timeout = settings.push_timeout_seconds or 15
    async with httpx.AsyncClient(timeout=timeout, transport=_push_transport) as client:
        for provider, group in by_provider.items():
            try:
                if provider == PushProvider.EXPO:
                    delivered += await _send_expo(client, group, title, body, data)
                elif provider == PushProvider.FCM:
                    delivered += await _send_fcm(client, group, title, body, data)
                elif provider == PushProvider.WEBHOOK:
                    delivered += await _send_webhook(client, group, title, body, data)
            except PushNotConfigured as exc:
                skipped.append(str(exc))
            except PushDeliveryError as exc:
                errors.append(str(exc))
            except httpx.HTTPError as exc:
                errors.append(f"{provider.value} push request failed: {exc}")

    if delivered:
        return {"status": "sent", "delivered": delivered, "errors": errors}
    if errors:
        return {"status": "failed", "delivered": 0, "errors": errors}
    return {"status": "skipped", "delivered": 0, "reason": "; ".join(skipped) or "no usable device"}


def masked_token(token: str) -> str:
    """Never return a full push token: it is enough to push to that phone."""
    token = token or ""
    if len(token) <= 8:
        return "…"
    return "…" + token[-6:]
