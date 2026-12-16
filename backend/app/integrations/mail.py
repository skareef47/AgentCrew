"""Outlook mail through Microsoft Graph (real calls, no simulation).

Agents use these functions through the mail tools in app.agents.tools:
search and read the connected mailbox, create drafts, and send a draft.
Access comes from the workspace's connected Outlook integration; when none
is connected the caller gets an honest error telling the user to connect it.

Sending is a real, irreversible action: the mail_send tool only sends a
draft that already exists, and the agent is instructed to create the draft
first so the user can review it.
"""
from __future__ import annotations

import urllib.parse
import uuid

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.services import integration_service

GRAPH = "https://graph.microsoft.com/v1.0"

# Test seam: tests inject an httpx transport so the real request-building and
# response-parsing code runs against realistic Graph payloads, no network.
_mail_transport: httpx.AsyncBaseTransport | None = None


def set_mail_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    global _mail_transport
    _mail_transport = transport


class MailNotConnected(Exception):
    """No usable Outlook connection in this workspace."""


async def _token(db: AsyncSession, workspace_id: uuid.UUID) -> str:
    try:
        token = await integration_service.usable_access_token(db, workspace_id, "outlook")
    except Exception as exc:  # not_found etc. -> one clear message for the agent
        raise MailNotConnected(
            "No connected Outlook account in this workspace. Connect Outlook in "
            "Integrations first (Manager permission) and grant mail access."
        ) from exc
    if not token:
        raise MailNotConnected("The stored Outlook credential has no access token; reconnect Outlook.")
    return token


async def _graph(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    method: str,
    path: str,
    *,
    json_body: dict | None = None,
) -> dict:
    token = await _token(db, workspace_id)
    timeout = get_settings().integration_probe_timeout_seconds or 30
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    url = path if path.startswith("http") else f"{GRAPH}{path}"
    async with httpx.AsyncClient(timeout=timeout, transport=_mail_transport) as client:
        response = await client.request(method, url, headers=headers, json=json_body)
    if response.status_code == 401:
        raise MailNotConnected(
            "Outlook rejected the stored credential (it may have expired or been "
            "revoked). Reconnect Outlook in Integrations."
        )
    if response.status_code == 403:
        raise PermissionError(
            "The connected Outlook account was not granted this permission. "
            "Reconnect Outlook and accept mail read/write/send access."
        )
    if response.status_code >= 400:
        raise RuntimeError(f"Microsoft Graph HTTP {response.status_code}: {response.text[:300]}")
    if response.status_code == 204 or not response.content:
        return {}
    return response.json()


def _summarize_message(msg: dict) -> dict:
    sender = ((msg.get("from") or {}).get("emailAddress") or {})
    return {
        "id": msg.get("id"),
        "subject": msg.get("subject") or "(no subject)",
        "from": sender.get("address") or "",
        "from_name": sender.get("name") or "",
        "received": msg.get("receivedDateTime") or "",
        "unread": bool(msg.get("isRead") is False),
        "preview": (msg.get("bodyPreview") or "")[:200],
        "web_link": msg.get("webLink") or "",
    }


async def search_mail(
    db: AsyncSession, workspace_id: uuid.UUID, query: str, *, limit: int = 10
) -> list[dict]:
    """Search the mailbox. An empty query lists the newest messages."""
    limit = max(1, min(int(limit or 10), 25))
    if query.strip():
        encoded = urllib.parse.quote(f'"{query.strip()}"', safe="")
        path = (
            f"/me/messages?$search={encoded}"
            f"&$top={limit}&$select=id,subject,from,receivedDateTime,isRead,bodyPreview,webLink"
        )
    else:
        path = (
            f"/me/messages?$top={limit}"
            "&$select=id,subject,from,receivedDateTime,isRead,bodyPreview,webLink"
            "&$orderby=receivedDateTime desc"
        )
    data = await _graph(db, workspace_id, "GET", path)
    return [_summarize_message(m) for m in data.get("value") or []]


async def read_mail(db: AsyncSession, workspace_id: uuid.UUID, message_id: str) -> dict:
    msg = await _graph(
        db,
        workspace_id,
        "GET",
        f"/me/messages/{message_id}?$select=id,subject,from,toRecipients,ccRecipients,"
        "receivedDateTime,isRead,body,webLink,conversationId",
    )
    body = msg.get("body") or {}
    summary = _summarize_message(msg)
    summary.update(
        {
            "to": [r.get("emailAddress", {}).get("address", "") for r in msg.get("toRecipients") or []],
            "cc": [r.get("emailAddress", {}).get("address", "") for r in msg.get("ccRecipients") or []],
            "body_text": (body.get("content") or "")[:6000],
            "body_type": body.get("contentType") or "text",
            "conversation_id": msg.get("conversationId") or "",
        }
    )
    return summary


async def create_draft(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    to: list[str],
    subject: str,
    body: str,
    cc: list[str] | None = None,
) -> dict:
    def recipients(addresses):
        return [{"emailAddress": {"address": a}} for a in addresses if a]

    payload = {
        "subject": subject,
        "body": {"contentType": "Text", "content": body},
        "toRecipients": recipients(to),
    }
    if cc:
        payload["ccRecipients"] = recipients(cc)
    draft = await _graph(db, workspace_id, "POST", "/me/messages", json_body=payload)
    return {
        "draft_id": draft.get("id"),
        "subject": draft.get("subject") or subject,
        "to": to,
        "web_link": draft.get("webLink") or "",
        "note": "Draft saved in the mailbox. Use mail_send with this draft_id only when the user asked to send it.",
    }


async def send_draft(db: AsyncSession, workspace_id: uuid.UUID, draft_id: str) -> dict:
    await _graph(db, workspace_id, "POST", f"/me/messages/{draft_id}/send")
    # Graph returns 202 with no body on a successful send.
    return {"status": "sent", "draft_id": draft_id}
