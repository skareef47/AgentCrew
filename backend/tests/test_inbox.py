"""Inbox API: the in-app mail view over the connected mailbox.

The real request-building and parsing code runs against fake Graph payloads
through the transport seam; no network, no provider token in any response.
"""
import uuid

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.integrations import mail
from app.models.workspace import WorkspaceRole

from tests.test_agents import add_member, make_workspace
from tests.test_mail_tools import connect_outlook

PREFIX = "/api/v1/workspaces"


def inbox_transport(calls: list):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append({"method": request.method, "url": str(request.url)})
        path = request.url.path
        if path == "/v1.0/me":
            return httpx.Response(200, json={"mail": "me@acme.com", "userPrincipalName": "me@acme.com"})
        if path == "/v1.0/me/mailFolders":
            return httpx.Response(200, json={"value": [
                {"id": "F-INBOX", "displayName": "Inbox", "unreadItemCount": 2, "totalItemCount": 5},
                {"id": "F-SENT", "displayName": "Sent Items", "unreadItemCount": 0, "totalItemCount": 3},
                {"id": "F-DRAFTS", "displayName": "Drafts", "unreadItemCount": 0, "totalItemCount": 1},
            ]})
        if path == "/v1.0/me/mailFolders/F-INBOX/messages":
            return httpx.Response(200, json={"value": [
                {
                    "id": "M-1", "subject": "Invoice for March",
                    "from": {"emailAddress": {"address": "billing@vendor.com", "name": "Vendor Billing"}},
                    "toRecipients": [{"emailAddress": {"address": "me@acme.com"}}],
                    "receivedDateTime": "2026-03-01T09:00:00Z", "isRead": False,
                    "bodyPreview": "Please find the invoice.", "webLink": "https://outlook/x",
                    "conversationId": "CONV-1",
                },
                {
                    "id": "M-2", "subject": "Re: Invoice for March",
                    "from": {"emailAddress": {"address": "me@acme.com", "name": "Me"}},
                    "toRecipients": [{"emailAddress": {"address": "billing@vendor.com"}}],
                    "receivedDateTime": "2026-03-01T10:00:00Z", "isRead": True,
                    "bodyPreview": "Thanks, paid.", "webLink": "https://outlook/y",
                    "conversationId": "CONV-1",
                },
            ]})
        if path == "/v1.0/me/messages/M-1":
            if request.method == "PATCH":
                return httpx.Response(200, json={"id": "M-1", "isRead": True})
            return httpx.Response(200, json={
                "id": "M-1", "subject": "Invoice for March",
                "from": {"emailAddress": {"address": "billing@vendor.com", "name": "Vendor Billing"}},
                "toRecipients": [{"emailAddress": {"address": "me@acme.com"}}],
                "ccRecipients": [], "receivedDateTime": "2026-03-01T09:00:00Z", "isRead": False,
                "body": {"contentType": "text", "content": "Please find the March invoice attached."},
                "webLink": "https://outlook/x", "conversationId": "CONV-1",
            })
        if path == "/v1.0/me/messages":
            return httpx.Response(200, json={"value": [
                {"id": "M-1", "subject": "Invoice for March",
                 "from": {"emailAddress": {"address": "billing@vendor.com"}},
                 "receivedDateTime": "2026-03-01T09:00:00Z", "isRead": False,
                 "bodyPreview": "Please find the invoice.", "conversationId": "CONV-1"},
                {"id": "M-2", "subject": "Re: Invoice for March",
                 "from": {"emailAddress": {"address": "me@acme.com"}},
                 "receivedDateTime": "2026-03-01T10:00:00Z", "isRead": True,
                 "bodyPreview": "Thanks, paid.", "conversationId": "CONV-1"},
            ]})
        return httpx.Response(404, text=f"unexpected {request.method} {path}")

    return httpx.MockTransport(handler)


@pytest.fixture(autouse=True)
def _clear_transport():
    yield
    mail.set_mail_transport(None)


async def test_inbox_requires_a_connected_mailbox(client):
    ws = await make_workspace(client)
    r = await client.get(f"{PREFIX}/{ws['id']}/mail/folders")
    assert r.status_code == 409, r.text
    assert "Connect Outlook or Gmail" in r.json()["error"]["message"]


async def test_inbox_folders_messages_thread_and_read(client, db_engine):
    ws = await make_workspace(client)
    await connect_outlook(db_engine, ws["id"])
    calls: list = []
    mail.set_mail_transport(inbox_transport(calls))

    r = await client.get(f"{PREFIX}/{ws['id']}/mail/folders")
    assert r.status_code == 200, r.text
    folders = r.json()
    assert folders["account"] == "me@acme.com"
    assert [f["name"] for f in folders["folders"]] == ["Inbox", "Sent", "Drafts"]
    assert folders["folders"][0]["unread"] == 2

    r = await client.get(f"{PREFIX}/{ws['id']}/mail/messages", params={"folder_id": "F-INBOX"})
    assert r.status_code == 200, r.text
    body = r.json()
    # Two messages in one conversation collapse into one thread.
    assert body["count"] == 1
    thread = body["threads"][0]
    assert thread["subject"] == "Invoice for March"
    assert thread["count"] == 2
    assert thread["unread"] is True

    r = await client.get(f"{PREFIX}/{ws['id']}/mail/messages/M-1")
    assert r.status_code == 200, r.text
    msg = r.json()
    assert "March invoice" in msg["body_text"]
    assert msg["to"] == ["me@acme.com"]
    assert msg["thread_id"] == "CONV-1"
    assert [m["id"] for m in msg["thread"]] == ["M-1", "M-2"]

    # Nothing ever leaks the provider token.
    assert "test-token" not in r.text

    r = await client.post(f"{PREFIX}/{ws['id']}/mail/messages/M-1/read")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "read"
    assert any(c["method"] == "PATCH" for c in calls)

    # Search goes through $search instead of the folder listing.
    r = await client.get(f"{PREFIX}/{ws['id']}/mail/messages", params={"query": "invoice"})
    assert r.status_code == 200
    assert any("$search=" in c["url"] for c in calls)


async def test_inbox_is_workspace_scoped(client, db_engine):
    ws = await make_workspace(client)
    other = await make_workspace(client, "Other")
    await connect_outlook(db_engine, ws["id"])
    mail.set_mail_transport(inbox_transport([]))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    member = await add_member(client, other["id"], db_engine, "inbox-member", role=WorkspaceRole.MEMBER)
    from app.integrations import mail as mail_mod

    async with factory() as db:
        with pytest.raises(Exception) as excinfo:
            await mail_mod.inbox_folders(db, uuid.UUID(other["id"]))
        # The other workspace has no mailbox: honest error, not the first one's mail.
        assert "No connected mailbox" in str(excinfo.value)
        assert member is not None
