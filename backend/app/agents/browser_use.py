"""Browser Use Cloud client (Phase 11): one cloud browser per agent.

Talks to the Browser Use Cloud API v4 (https://api.browser-use.com/api/v4):
  POST  /browsers                create a session -> {id, cdpUrl, liveUrl, ...}
  GET   /browsers/{id}           session detail
  PATCH /browsers/{id} {"action":"stop"}   stop (closing CDP does NOT stop it)

Auth is the X-Browser-Use-API-Key header (no Bearer prefix). The key comes
from settings (BROWSER_USE_API_KEY in .env) and is never logged. The CDP URL
returned by the provider embeds the account credential, so callers must
treat it as a secret: it is stored Fernet-encrypted and never serialized
into API responses.

If no key is configured, methods raise ComputerNotConfigured — the service
reports that honestly instead of faking a computer.
"""
from __future__ import annotations

from datetime import datetime

import httpx

from app.core.config import get_settings


class ComputerError(Exception):
    """Provider returned an error or an unusable response."""


class ComputerNotConfigured(Exception):
    """No BROWSER_USE_API_KEY configured. Never faked."""


def _parse_dt(value):
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


class BrowserUseClient:
    def __init__(self, api_key: str | None = None, base_url: str = "", timeout: float = 30.0):
        settings = get_settings()
        self.api_key = (settings.browser_use_api_key if api_key is None else api_key).strip()
        self.base_url = (base_url or settings.browser_use_base_url).rstrip("/")
        self.timeout = timeout or settings.browser_use_timeout_seconds

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def _headers(self) -> dict:
        return {
            "X-Browser-Use-API-Key": self.api_key,
            "Content-Type": "application/json",
        }

    def _check(self) -> None:
        if not self.configured:
            raise ComputerNotConfigured(
                "Browser Use is not configured (set BROWSER_USE_API_KEY in backend/.env)"
            )

    async def _request(self, method: str, path: str, json_body: dict | None = None) -> dict:
        self._check()
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.request(
                    method, f"{self.base_url}{path}", headers=self._headers(), json=json_body
                )
        except httpx.HTTPError as exc:
            raise ComputerError(f"Browser Use request failed: {exc.__class__.__name__}") from exc
        if resp.status_code >= 400:
            # Never echo the request (it carries the key header); the provider
            # error body is safe to surface as a short detail.
            detail = ""
            try:
                body = resp.json()
                if isinstance(body, dict):
                    detail = str(body.get("detail") or body.get("message") or "")[:200]
            except Exception:
                pass
            raise ComputerError(
                f"Browser Use returned HTTP {resp.status_code}" + (f": {detail}" if detail else "")
            )
        try:
            data = resp.json()
        except Exception as exc:
            raise ComputerError("Browser Use returned a non-JSON response") from exc
        return data if isinstance(data, dict) else {"data": data}

    async def create_session(self, metadata: dict | None = None, timeout_minutes: int | None = None) -> dict:
        """Create a cloud browser; returns the raw session dict."""
        settings = get_settings()
        minutes = timeout_minutes or settings.browser_use_timeout_minutes
        body: dict = {}
        if metadata:
            body["metadata"] = {str(k): str(v) for k, v in list(metadata.items())[:10]}
        if minutes:
            body["timeout"] = max(1, min(240, int(minutes)))
        return await self._request("POST", "/browsers", body)

    async def get_session(self, session_id: str) -> dict:
        return await self._request("GET", f"/browsers/{session_id}")

    async def stop_session(self, session_id: str) -> dict:
        return await self._request("PATCH", f"/browsers/{session_id}", {"action": "stop"})


def normalize_session(raw: dict) -> dict:
    """Provider session payload -> the fields we persist/return."""
    return {
        "session_id": str(raw.get("id") or ""),
        "cdp_url": raw.get("cdpUrl") or raw.get("cdp_url") or "",
        "live_url": raw.get("liveUrl") or raw.get("live_url") or "",
        "status": str(raw.get("status") or "").lower(),
        "timeout_at": _parse_dt(raw.get("timeoutAt")),
        "started_at": _parse_dt(raw.get("startedAt")),
        "finished_at": _parse_dt(raw.get("finishedAt")),
    }
