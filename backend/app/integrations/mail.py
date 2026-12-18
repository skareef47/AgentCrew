"""Workspace mail for agents: Outlook (Microsoft Graph) or Gmail.

Agents use these functions through the mail tools in app.agents.tools:
search and read the connected mailbox, create drafts, and send a draft.
The mailbox comes from the workspace's connected Outlook or Gmail
integration (Outlook wins when both are connected); when neither is
connected the caller gets an honest error telling the user to connect one.

Sending is a real, irreversible action: the mail_send tool only sends a
draft that already exists, and the agent is instructed to create the draft
first so the user can review it.
"""
from __future__ import annotations

import base64
import urllib.parse
import uuid
from email.message import EmailMessage

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.services import integration_service

GRAPH = "https://graph.microsoft.com/v1.0"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"

# Test seam: tests inject an httpx transport so the real request-building and
# response-parsing code runs against realistic Graph payloads, no network.
_mail_transport: httpx.AsyncBaseTransport | None = None


def set_mail_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    global _mail_transport
    _mail_transport = transport


class MailNotConnected(Exception):
    """No usable Outlook or Gmail connection in this workspace."""


async def _mailbox(db: AsyncSession, workspace_id: uuid.UUID) -> str:
    """Which connected mailbox the mail tools use: 'outlook' or 'gmail'."""
    for slug in ("outlook", "gmail"):
        try:
            if await integration_service.usable_access_token(db, workspace_id, slug):
                return slug
        except Exception:
            continue
    raise MailNotConnected(
        "No connected mailbox in this workspace. Connect Outlook or Gmail in "
        "Integrations first (Manager permission) and grant mail access."
    )


async def _token(db: AsyncSession, workspace_id: uuid.UUID) -> str:
    slug = await _mailbox(db, workspace_id)
    token = await integration_service.usable_access_token(db, workspace_id, slug)
    if not token:
        raise MailNotConnected(f"The stored {slug} credential has no access token; reconnect it.")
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


async def _gmail(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    method: str,
    path: str,
    *,
    params: dict | list | None = None,
    json_body: dict | None = None,
) -> dict:
    token = await _token(db, workspace_id)
    timeout = get_settings().integration_probe_timeout_seconds or 30
    headers = {"Authorization": f"Bearer {token}"}
    if json_body is not None:
        headers["Content-Type"] = "application/json"
    async with httpx.AsyncClient(timeout=timeout, transport=_mail_transport) as client:
        response = await client.request(
            method, f"{GMAIL}{path}", headers=headers, params=params, json=json_body
        )
    if response.status_code == 401:
        raise MailNotConnected(
            "Gmail rejected the stored credential (it may have expired or been "
            "revoked). Reconnect Gmail in Integrations."
        )
    if response.status_code == 403:
        raise PermissionError(
            "The connected Gmail account was not granted this permission. "
            "Reconnect Gmail and accept modify/send access."
        )
    if response.status_code >= 400:
        raise RuntimeError(f"Gmail HTTP {response.status_code}: {response.text[:300]}")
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


def _header(payload: dict, name: str) -> str:
    for h in payload.get("headers") or []:
        if (h.get("name") or "").lower() == name.lower():
            return h.get("value") or ""
    return ""


def _gmail_body(payload: dict, *, max_chars: int = 6000) -> tuple[str, str]:
    """(text, type): walks the MIME tree and prefers text/plain."""
    plain: list[str] = []
    html: list[str] = []

    def walk(part: dict) -> None:
        mime = part.get("mimeType") or ""
        data = (part.get("body") or {}).get("data")
        if data and mime in ("text/plain", "text/html"):
            try:
                text = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode(
                    "utf-8", errors="replace"
                )
            except Exception:
                text = ""
            (plain if mime == "text/plain" else html).append(text)
        for child in part.get("parts") or []:
            walk(child)

    walk(payload)
    if plain:
        return "\n".join(plain)[:max_chars], "text"
    return "\n".join(html)[:max_chars], "html"


def _gmail_summary(msg: dict) -> dict:
    payload = msg.get("payload") or {}
    labels = msg.get("labelIds") or []
    return {
        "id": msg.get("id"),
        "subject": _header(payload, "Subject") or "(no subject)",
        "from": _header(payload, "From"),
        "from_name": "",
        "received": _header(payload, "Date"),
        "unread": "UNREAD" in labels,
        "preview": msg.get("snippet") or "",
        "web_link": "https://mail.google.com/mail/u/0/#all/" + (msg.get("id") or ""),
    }


def _gmail_raw(to: list[str], subject: str, body: str, cc: list[str] | None = None) -> str:
    msg = EmailMessage()
    msg["To"] = ", ".join(to)
    if cc:
        msg["Cc"] = ", ".join(cc)
    msg["Subject"] = subject
    msg.set_content(body)
    return base64.urlsafe_b64encode(msg.as_bytes()).decode()


async def search_mail(
    db: AsyncSession, workspace_id: uuid.UUID, query: str, *, limit: int = 10
) -> list[dict]:
    """Search the mailbox. An empty query lists the newest messages."""
    limit = max(1, min(int(limit or 10), 25))
    if await _mailbox(db, workspace_id) == "gmail":
        return await _gmail_search(db, workspace_id, query, limit)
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


async def _gmail_search(
    db: AsyncSession, workspace_id: uuid.UUID, query: str, limit: int
) -> list[dict]:
    params = {"maxResults": str(limit)}
    if query.strip():
        params["q"] = query.strip()
    listed = await _gmail(db, workspace_id, "GET", "/messages", params=params)
    out: list[dict] = []
    for ref in (listed.get("messages") or [])[:limit]:
        msg = await _gmail(
            db, workspace_id, "GET", f"/messages/{ref['id']}",
            # Gmail wants metadataHeaders repeated, not comma-joined.
            params=[
                ("format", "metadata"),
                ("metadataHeaders", "Subject"),
                ("metadataHeaders", "From"),
                ("metadataHeaders", "Date"),
            ],
        )
        out.append(_gmail_summary(msg))
    return out


async def read_mail(db: AsyncSession, workspace_id: uuid.UUID, message_id: str) -> dict:
    if await _mailbox(db, workspace_id) == "gmail":
        msg = await _gmail(db, workspace_id, "GET", f"/messages/{message_id}", params={"format": "full"})
        payload = msg.get("payload") or {}
        body_text, body_type = _gmail_body(payload)
        summary = _gmail_summary(msg)
        summary.update({
            "to": [a.strip() for a in _header(payload, "To").split(",") if a.strip()],
            "cc": [a.strip() for a in _header(payload, "Cc").split(",") if a.strip()],
            "body_text": body_text,
            "body_type": body_type,
            "conversation_id": msg.get("threadId") or "",
        })
        return summary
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
    if await _mailbox(db, workspace_id) == "gmail":
        draft = await _gmail(
            db, workspace_id, "POST", "/drafts",
            json_body={"message": {"raw": _gmail_raw(to, subject, body, cc)}},
        )
        return {
            "draft_id": draft.get("id"),
            "subject": subject,
            "to": to,
            "web_link": "",
            "note": "Draft saved in Gmail. Use mail_send with this draft_id only when the user asked to send it.",
        }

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
    if await _mailbox(db, workspace_id) == "gmail":
        sent = await _gmail(db, workspace_id, "POST", "/drafts/send", json_body={"id": draft_id})
        return {"status": "sent", "draft_id": draft_id, "message_id": sent.get("id") or ""}
    await _graph(db, workspace_id, "POST", f"/me/messages/{draft_id}/send")
    # Graph returns 202 with no body on a successful send.
    return {"status": "sent", "draft_id": draft_id}


# ---------------- Inbox (the in-app mail view) ----------------
# These power the Inbox page: the mailbox's folders, the messages in one
# folder, one full message, and the thread it belongs to. They read the
# same connected mailbox as the agent tools and never expose credentials.


def _folder_of(msg: dict) -> str:
    parent = msg.get("parentFolderId") or ""
    if msg.get("isDraft"):
        return "drafts"
    if msg.get("isJunk"):
        return "junk"
    if msg.get("isArchive"):
        return "archive"
    # Graph folder ids are opaque; well-known names come back on the folder
    # endpoint, which inbox() reads. Fall back on the folder id.
    return parent


async def inbox_folders(db: AsyncSession, workspace_id: uuid.UUID) -> dict:
    """The account's mail folders with unread counts, for the Inbox sidebar."""
    mailbox = await _mailbox(db, workspace_id)
    out: list[dict] = []
    if mailbox == "gmail":
        labels = await _gmail(db, workspace_id, "GET", "/labels")
        wanted = {"INBOX": "Inbox", "SENT": "Sent", "DRAFT": "Drafts", "TRASH": "Trash", "SPAM": "Spam"}
        for label in labels.get("labels") or []:
            lid = label.get("id") or ""
            if lid in wanted:
                out.append({
                    "id": lid,
                    "name": wanted[lid],
                    "unread": int(label.get("messagesUnread") or 0),
                    "total": int(label.get("messagesTotal") or 0),
                })
        order = ["Inbox", "Sent", "Drafts", "Spam", "Trash"]
        out.sort(key=lambda f: order.index(f["name"]) if f["name"] in order else 99)
        return {"mailbox": mailbox, "account": "", "folders": out}

    account = await _graph(db, workspace_id, "GET", "/me?$select=mail,userPrincipalName")
    folders = await _graph(
        db,
        workspace_id,
        "GET",
        "/me/mailFolders?$top=50&$select=id,displayName,unreadItemCount,totalItemCount",
    )
    keep = {"Inbox", "Sent Items", "Drafts", "Junk Email", "Archive", "Deleted Items"}
    for f in folders.get("value") or []:
        name = f.get("displayName") or ""
        if name in keep:
            out.append({
                "id": f.get("id") or "",
                "name": "Trash" if name == "Deleted Items" else ("Spam" if name == "Junk Email" else name.replace(" Items", "")),
                "unread": int(f.get("unreadItemCount") or 0),
                "total": int(f.get("totalItemCount") or 0),
            })
    return {"mailbox": mailbox, "account": account.get("mail") or account.get("userPrincipalName") or "", "folders": out}


async def inbox_threads(
    db: AsyncSession, workspace_id: uuid.UUID, *, folder_id: str = "", query: str = "", limit: int = 25
) -> dict:
    """Messages in one folder (or search hits), newest first, grouped into threads."""
    limit = max(1, min(int(limit or 25), 50))
    mailbox = await _mailbox(db, workspace_id)

    if mailbox == "gmail":
        label = (folder_id or "INBOX").upper()
        params = [("maxResults", str(limit))]
        if query.strip():
            params.append(("q", query.strip()))
        else:
            params.append(("labelIds", label))
        listed = await _gmail(db, workspace_id, "GET", "/messages", params=params)
        messages: list[dict] = []
        for ref in (listed.get("messages") or [])[:limit]:
            msg = await _gmail(
                db, workspace_id, "GET", f"/messages/{ref['id']}",
                params=[
                    ("format", "metadata"),
                    ("metadataHeaders", "Subject"),
                    ("metadataHeaders", "From"),
                    ("metadataHeaders", "To"),
                    ("metadataHeaders", "Date"),
                ],
            )
            row = _gmail_summary(msg)
            row["thread_id"] = msg.get("threadId") or ref.get("threadId") or ""
            row["to"] = _header(msg.get("payload") or {}, "To")
            messages.append(row)
    else:
        select_fields = "id,subject,from,toRecipients,receivedDateTime,isRead,bodyPreview,webLink,conversationId,parentFolderId,isDraft"
        if query.strip():
            encoded = urllib.parse.quote(f'"{query.strip()}"', safe="")
            path = f"/me/messages?$search={encoded}&$top={limit}&$select={select_fields}"
        else:
            base = f"/me/mailFolders/{folder_id}/messages" if folder_id else "/me/messages"
            path = f"{base}?$top={limit}&$select={select_fields}&$orderby=receivedDateTime desc"
        data = await _graph(db, workspace_id, "GET", path)
        messages = []
        for m in data.get("value") or []:
            row = _summarize_message(m)
            row["thread_id"] = m.get("conversationId") or ""
            row["to"] = ", ".join(
                r.get("emailAddress", {}).get("address", "") for r in m.get("toRecipients") or []
            )
            messages.append(row)

    threads: list[dict] = []
    by_thread: dict[str, dict] = {}
    for m in messages:
        key = m.get("thread_id") or m.get("id") or ""
        if key in by_thread:
            t = by_thread[key]
            t["count"] += 1
            t["unread"] = t["unread"] or m["unread"]
            continue
        t = {
            "thread_id": key,
            "id": m.get("id"),
            "subject": m.get("subject"),
            "from": m.get("from"),
            "from_name": m.get("from_name"),
            "to": m.get("to"),
            "received": m.get("received"),
            "unread": m.get("unread"),
            "preview": m.get("preview"),
            "web_link": m.get("web_link"),
            "count": 1,
        }
        by_thread[key] = t
        threads.append(t)
    return {"mailbox": mailbox, "threads": threads, "count": len(threads)}


async def inbox_message(db: AsyncSession, workspace_id: uuid.UUID, message_id: str) -> dict:
    """One full message plus the rest of its thread (oldest first)."""
    mailbox = await _mailbox(db, workspace_id)
    if mailbox == "gmail":
        msg = await _gmail(db, workspace_id, "GET", f"/messages/{message_id}", params={"format": "full"})
        payload = msg.get("payload") or {}
        body_text, body_type = _gmail_body(payload)
        summary = _gmail_summary(msg)
        summary.update({
            "to": [a.strip() for a in _header(payload, "To").split(",") if a.strip()],
            "cc": [a.strip() for a in _header(payload, "Cc").split(",") if a.strip()],
            "body_text": body_text,
            "body_type": body_type,
            "thread_id": msg.get("threadId") or "",
        })
        thread_msgs: list[dict] = []
        if summary["thread_id"]:
            thread = await _gmail(db, workspace_id, "GET", f"/threads/{summary['thread_id']}")
            thread_msgs = [
                {"id": m.get("id"), "from": _header(m.get("payload") or {}, "From"),
                 "received": _header(m.get("payload") or {}, "Date"),
                 "preview": m.get("snippet") or ""}
                for m in thread.get("messages") or []
            ]
        summary["thread"] = thread_msgs
        return summary

    msg = await _graph(
        db,
        workspace_id,
        "GET",
        f"/me/messages/{message_id}?$select=id,subject,from,toRecipients,ccRecipients,"
        "receivedDateTime,isRead,body,webLink,conversationId",
    )
    body = msg.get("body") or {}
    summary = _summarize_message(msg)
    summary.update({
        "to": [r.get("emailAddress", {}).get("address", "") for r in msg.get("toRecipients") or []],
        "cc": [r.get("emailAddress", {}).get("address", "") for r in msg.get("ccRecipients") or []],
        "body_text": (body.get("content") or "")[:6000],
        "body_type": body.get("contentType") or "text",
        "thread_id": msg.get("conversationId") or "",
    })
    thread_msgs = []
    if summary["thread_id"]:
        encoded = urllib.parse.quote(f'"{summary["thread_id"]}"', safe="")
        siblings = await _graph(
            db,
            workspace_id,
            "GET",
            f"/me/messages?$search={encoded}&$top=25"
            "&$select=id,subject,from,receivedDateTime,isRead,bodyPreview",
        )
        thread_msgs = [
            {"id": m.get("id"), "from": ((m.get("from") or {}).get("emailAddress") or {}).get("address", ""),
             "received": m.get("receivedDateTime") or "", "preview": m.get("bodyPreview") or ""}
            for m in siblings.get("value") or []
            if (m.get("conversationId") or summary["thread_id"]) == summary["thread_id"]
        ]
        thread_msgs.sort(key=lambda m: m["received"])
    summary["thread"] = thread_msgs
    return summary


async def mark_read(db: AsyncSession, workspace_id: uuid.UUID, message_id: str) -> dict:
    """Mark a message read (opening it in the inbox is a real read)."""
    mailbox = await _mailbox(db, workspace_id)
    if mailbox == "gmail":
        await _gmail(db, workspace_id, "POST", f"/messages/{message_id}/modify",
                     json_body={"removeLabelIds": ["UNREAD"]})
        return {"status": "read", "id": message_id}
    await _graph(db, workspace_id, "PATCH", f"/me/messages/{message_id}", json_body={"isRead": True})
    return {"status": "read", "id": message_id}
