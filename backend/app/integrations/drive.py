"""Google Drive access for agents (real calls, no simulation).

Agents use these through the drive tools in app.agents.tools: search the
connected Drive, read text documents, and create new files. Access comes from
the workspace's connected Google Drive integration; when none is connected the
caller gets an honest error telling the user to connect it.

Writes use the narrow drive.file scope: the app may only create/manage files
it created itself, never modify the account's other documents.
"""
from __future__ import annotations

import json
import urllib.parse
import uuid

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.services import integration_service

DRIVE = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3"

# Text-ish types whose content we can read directly.
TEXT_MIMES = (
    "text/", "application/json", "application/xml", "application/csv",
    "application/javascript", "application/x-yaml",
)
# Google-native docs are exported to a readable format instead.
EXPORT_AS = {
    "application/vnd.google-apps.document": ("text/plain", ".txt"),
    "application/vnd.google-apps.spreadsheet": ("text/csv", ".csv"),
    "application/vnd.google-apps.presentation": ("text/plain", ".txt"),
}

# Test seam: tests inject an httpx transport so the real request-building and
# response-parsing code runs against realistic Drive payloads, no network.
_drive_transport: httpx.AsyncBaseTransport | None = None


def set_drive_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    global _drive_transport
    _drive_transport = transport


class DriveNotConnected(Exception):
    """No usable Google Drive connection in this workspace."""


async def _token(db: AsyncSession, workspace_id: uuid.UUID) -> str:
    try:
        token = await integration_service.usable_access_token(db, workspace_id, "google_drive")
    except Exception as exc:  # not_found etc. -> one clear message for the agent
        raise DriveNotConnected(
            "No connected Google Drive account in this workspace. Connect Google Drive "
            "in Integrations first (Manager permission)."
        ) from exc
    if not token:
        raise DriveNotConnected("The stored Drive credential has no access token; reconnect Google Drive.")
    return token


async def _request(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    method: str,
    url: str,
    *,
    params: dict | None = None,
    content: bytes | None = None,
    content_type: str | None = None,
):
    token = await _token(db, workspace_id)
    timeout = get_settings().integration_probe_timeout_seconds or 30
    headers = {"Authorization": f"Bearer {token}"}
    if content_type:
        headers["Content-Type"] = content_type
    async with httpx.AsyncClient(timeout=timeout, transport=_drive_transport) as client:
        response = await client.request(method, url, headers=headers, params=params, content=content)
    if response.status_code == 401:
        raise DriveNotConnected(
            "Google rejected the stored Drive credential (expired or revoked). "
            "Reconnect Google Drive in Integrations."
        )
    if response.status_code == 403:
        raise PermissionError(
            "The connected Google account lacks the Drive permission this needs. "
            "Reconnect Google Drive and accept file access."
        )
    if response.status_code >= 400:
        raise RuntimeError(f"Google Drive HTTP {response.status_code}: {response.text[:300]}")
    return response


def _summary(item: dict) -> dict:
    return {
        "id": item.get("id"),
        "name": item.get("name") or "(untitled)",
        "mime_type": item.get("mimeType") or "",
        "modified": item.get("modifiedTime") or "",
        "owners": [o.get("emailAddress") or "" for o in item.get("owners") or []],
        "size": item.get("size") or "",
        "web_link": item.get("webViewLink") or "",
    }


async def search_files(
    db: AsyncSession, workspace_id: uuid.UUID, query: str, *, limit: int = 10
) -> list[dict]:
    """Search Drive by name/content words; empty query lists recent files."""
    limit = max(1, min(int(limit or 10), 25))
    q = "trashed = false"
    if query.strip():
        safe = query.strip().replace("'", "\\'")
        q += f" and (name contains '{safe}' or fullText contains '{safe}')"
    data = await _request(
        db, workspace_id, "GET", f"{DRIVE}/files",
        params={
            "q": q,
            "pageSize": str(limit),
            "orderBy": "modifiedTime desc",
            "fields": "files(id,name,mimeType,modifiedTime,owners(emailAddress),size,webViewLink)",
        },
    )
    return [_summary(item) for item in data.json().get("files") or []]


async def read_file(db: AsyncSession, workspace_id: uuid.UUID, file_id: str, *, max_chars: int = 8000) -> dict:
    meta = await _request(
        db, workspace_id, "GET", f"{DRIVE}/files/{file_id}",
        params={"fields": "id,name,mimeType,modifiedTime,owners(emailAddress),size,webViewLink"},
    )
    info = _summary(meta.json())
    mime = info["mime_type"]
    if mime in EXPORT_AS:
        export_mime, _ext = EXPORT_AS[mime]
        body = await _request(
            db, workspace_id, "GET", f"{DRIVE}/files/{file_id}/export",
            params={"mimeType": export_mime},
        )
        text = body.text
        info["exported_as"] = export_mime
    elif any(mime.startswith(t) for t in TEXT_MIMES):
        body = await _request(db, workspace_id, "GET", f"{DRIVE}/files/{file_id}",
                              params={"alt": "media"})
        text = body.text
    else:
        info["note"] = (
            f"{mime or 'This file'} is binary; its text cannot be read here. "
            "Use its web link or download it through the UI."
        )
        return info
    info["text"] = text[:max_chars]
    info["truncated"] = len(text) > max_chars
    return info


async def create_file(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    name: str,
    content: str,
    mime_type: str = "text/plain",
    folder_id: str = "",
) -> dict:
    """Create a new file in Drive (drive.file scope: only files this app creates)."""
    metadata: dict = {"name": name, "mimeType": mime_type}
    if folder_id:
        metadata["parents"] = [folder_id]
    boundary = "agentarena-drive-boundary"
    body = (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
        f"{json.dumps(metadata)}\r\n"
        f"--{boundary}\r\nContent-Type: {mime_type}\r\n\r\n{content}\r\n"
        f"--{boundary}--"
    ).encode("utf-8")
    response = await _request(
        db, workspace_id, "POST",
        f"{UPLOAD}/files?uploadType=multipart&fields=id,name,mimeType,webViewLink",
        content=body,
        content_type=f"multipart/related; boundary={boundary}",
    )
    return _summary(response.json())
