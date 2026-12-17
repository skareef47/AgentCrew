"""Mail tools: Outlook via Microsoft Graph, exercised against fake Graph
payloads through the transport seam (the real request-building and parsing
code runs; no network). Proves the confirmation gate on sending.
"""
import json
import uuid

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.integrations import mail
from app.models.integration import Integration, IntegrationStatus, IntegrationAuthKind
from app.models.workspace import WorkspaceMember
from app.security.secrets import encrypt_credentials
from app.agents.tools import ToolContext, execute_tool

from tests.test_agents import make_workspace


def graph_transport(calls: list, *, status_override: int | None = None):
    """A transport that answers realistic Graph payloads and records calls."""

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append({"method": request.method, "url": str(request.url),
                      "body": json.loads(request.content) if request.content else None})
        if status_override:
            return httpx.Response(status_override, text="denied")
        path = request.url.path
        if path.endswith("/me/messages") and request.method == "GET":
            return httpx.Response(200, json={"value": [
                {
                    "id": "AAMk-1",
                    "subject": "Invoice for March",
                    "from": {"emailAddress": {"address": "billing@vendor.com", "name": "Vendor Billing"}},
                    "receivedDateTime": "2026-03-01T09:00:00Z",
                    "isRead": False,
                    "bodyPreview": "Please find the March invoice attached.",
                    "webLink": "https://outlook.office365.com/owa/?ItemID=AAMk-1",
                }
            ]})
        if path.endswith("/me/messages") and request.method == "POST":
            return httpx.Response(201, json={
                "id": "DRAFT-1",
                "subject": "Re: Invoice for March",
                "webLink": "https://outlook.office365.com/owa/?ItemID=DRAFT-1",
            })
        if path.endswith("/me/messages/AAMk-1"):
            return httpx.Response(200, json={
                "id": "AAMk-1",
                "subject": "Invoice for March",
                "from": {"emailAddress": {"address": "billing@vendor.com", "name": "Vendor Billing"}},
                "toRecipients": [{"emailAddress": {"address": "me@acme.com"}}],
                "receivedDateTime": "2026-03-01T09:00:00Z",
                "isRead": False,
                "body": {"contentType": "text", "content": "Please find the March invoice attached."},
                "webLink": "https://outlook.office365.com/owa/?ItemID=AAMk-1",
                "conversationId": "CONV-1",
            })
        if path.endswith("/send"):
            return httpx.Response(202)
        return httpx.Response(404, text=f"unexpected {request.method} {path}")

    return httpx.MockTransport(handler)


async def connect_outlook(db_engine, ws_id: str) -> None:
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        user_id = (
            await db.execute(
                select(WorkspaceMember.user_id).where(
                    WorkspaceMember.workspace_id == uuid.UUID(ws_id)
                )
            )
        ).scalars().first()
        db.add(Integration(
            workspace_id=uuid.UUID(ws_id),
            provider="outlook",
            display_name="Outlook",
            account_label="me@acme.com",
            auth_kind=IntegrationAuthKind.OAUTH2,
            status=IntegrationStatus.CONNECTED,
            scopes=["Mail.Read", "Mail.ReadWrite", "Mail.Send"],
            encrypted_credentials=encrypt_credentials({"access_token": "test-token"}),
            credential_hint="test",
            connected_by_id=user_id,
        ))
        await db.commit()


@pytest.fixture(autouse=True)
def _clear_transport():
    yield
    mail.set_mail_transport(None)


class Ctx:
    def __init__(self, db, ws_id):
        self.db = db
        self.ws_id = ws_id


@pytest.mark.asyncio
async def test_mail_tools_require_a_connection(client, db_engine):
    ws = await make_workspace(client)
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())
        out = json.loads(await execute_tool(ctx, "mail_search", '{"query": "invoice"}'))
        assert "No connected mailbox" in out["error"]
        assert "Outlook or Gmail" in out["error"]


@pytest.mark.asyncio
async def test_mail_search_read_draft_and_send_confirmation(client, db_engine):
    ws = await make_workspace(client)
    await connect_outlook(db_engine, ws["id"])
    calls: list = []
    mail.set_mail_transport(graph_transport(calls))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())

        found = json.loads(await execute_tool(ctx, "mail_search", '{"query": "invoice"}'))
        assert found["count"] == 1
        assert found["messages"][0]["subject"] == "Invoice for March"
        assert "$search=" in calls[0]["url"]

        full = json.loads(await execute_tool(ctx, "mail_read", '{"message_id": "AAMk-1"}'))
        assert "March invoice" in full["body_text"]
        assert full["to"] == ["me@acme.com"]

        draft = json.loads(await execute_tool(
            ctx, "mail_draft",
            '{"to": ["billing@vendor.com"], "subject": "Re: Invoice for March", "body": "Thanks."}',
        ))
        assert draft["draft_id"] == "DRAFT-1"

        # First send attempt only asks for confirmation — nothing is sent.
        first = json.loads(await execute_tool(ctx, "mail_send", '{"draft_id": "DRAFT-1"}'))
        assert first["status"] == "confirmation_required"
        assert not any(c["url"].endswith("/send") for c in calls)

        # After the user confirms, the real send happens.
        sent = json.loads(await execute_tool(
            ctx, "mail_send", '{"draft_id": "DRAFT-1", "confirmed": true}'
        ))
        assert sent["status"] == "sent"
        assert any(c["url"].endswith("/send") for c in calls)


@pytest.mark.asyncio
async def test_mail_permission_error_is_honest(client, db_engine):
    ws = await make_workspace(client)
    await connect_outlook(db_engine, ws["id"])
    mail.set_mail_transport(graph_transport([], status_override=403))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())
        out = json.loads(await execute_tool(ctx, "mail_search", '{"query": "x"}'))
        assert "permission" in out["error"].lower()


# ---------------- Gmail ----------------

import base64


def gmail_transport(calls: list, *, status_override: int | None = None):
    """Answers realistic Gmail payloads and records calls."""

    def b64(text: str) -> str:
        return base64.urlsafe_b64encode(text.encode()).decode()

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append({"method": request.method, "url": str(request.url),
                      "body": json.loads(request.content) if request.content else None})
        if status_override:
            return httpx.Response(status_override, json={"error": {"message": "denied"}})
        path = request.url.path
        if path == "/gmail/v1/users/me/messages" and request.method == "GET":
            assert request.url.params.get("q") == "invoice"
            return httpx.Response(200, json={"messages": [{"id": "GM-1", "threadId": "T-1"}]})
        if path == "/gmail/v1/users/me/messages/GM-1" and request.method == "GET":
            if request.url.params.get("format") == "metadata":
                return httpx.Response(200, json={
                    "id": "GM-1", "labelIds": ["INBOX", "UNREAD"], "snippet": "March invoice attached",
                    "payload": {"headers": [
                        {"name": "Subject", "value": "Invoice for March"},
                        {"name": "From", "value": "Vendor Billing <billing@vendor.com>"},
                        {"name": "Date", "value": "Mon, 2 Mar 2026 09:00:00 +0530"},
                    ]},
                })
            return httpx.Response(200, json={
                "id": "GM-1", "threadId": "T-1", "labelIds": ["INBOX"],
                "payload": {
                    "mimeType": "multipart/alternative",
                    "headers": [
                        {"name": "Subject", "value": "Invoice for March"},
                        {"name": "From", "value": "Vendor Billing <billing@vendor.com>"},
                        {"name": "To", "value": "me@acme.com"},
                        {"name": "Date", "value": "Mon, 2 Mar 2026 09:00:00 +0530"},
                    ],
                    "parts": [
                        {"mimeType": "text/plain", "body": {"data": b64("March invoice attached.")}},
                        {"mimeType": "text/html", "body": {"data": b64("<p>March invoice attached.</p>")}},
                    ],
                },
            })
        if path == "/gmail/v1/users/me/drafts" and request.method == "POST":
            raw = request.content and json.loads(request.content)["message"]["raw"]
            decoded = base64.urlsafe_b64decode(raw).decode()
            assert "Subject: Re: Invoice for March" in decoded
            assert "To: billing@vendor.com" in decoded
            return httpx.Response(200, json={"id": "GDRAFT-1", "message": {"id": "GM-2"}})
        if path == "/gmail/v1/users/me/drafts/send" and request.method == "POST":
            assert json.loads(request.content)["id"] == "GDRAFT-1"
            return httpx.Response(200, json={"id": "GM-SENT-1"})
        return httpx.Response(404, json={"error": {"message": f"unexpected {request.method} {path}"}})

    return httpx.MockTransport(handler)


async def connect_gmail(db_engine, ws_id: str) -> None:
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        user_id = (
            await db.execute(
                select(WorkspaceMember.user_id).where(
                    WorkspaceMember.workspace_id == uuid.UUID(ws_id)
                )
            )
        ).scalars().first()
        db.add(Integration(
            workspace_id=uuid.UUID(ws_id),
            provider="gmail",
            display_name="Gmail",
            account_label="me@acme.com",
            auth_kind=IntegrationAuthKind.OAUTH2,
            status=IntegrationStatus.CONNECTED,
            scopes=["gmail.modify", "gmail.send"],
            encrypted_credentials=encrypt_credentials({"access_token": "test-token"}),
            credential_hint="test",
            connected_by_id=user_id,
        ))
        await db.commit()


async def test_gmail_search_read_draft_and_send(client, db_engine):
    ws = await make_workspace(client)
    await connect_gmail(db_engine, ws["id"])
    calls: list = []
    mail.set_mail_transport(gmail_transport(calls))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())

        found = json.loads(await execute_tool(ctx, "mail_search", '{"query": "invoice"}'))
        assert found["count"] == 1
        assert found["messages"][0]["subject"] == "Invoice for March"
        assert found["messages"][0]["unread"] is True

        full = json.loads(await execute_tool(ctx, "mail_read", '{"message_id": "GM-1"}'))
        assert "March invoice" in full["body_text"]
        assert full["body_type"] == "text"
        assert full["to"] == ["me@acme.com"]

        draft = json.loads(await execute_tool(
            ctx, "mail_draft",
            '{"to": ["billing@vendor.com"], "subject": "Re: Invoice for March", "body": "Thanks."}',
        ))
        assert draft["draft_id"] == "GDRAFT-1"

        first = json.loads(await execute_tool(ctx, "mail_send", '{"draft_id": "GDRAFT-1"}'))
        assert first["status"] == "confirmation_required"
        assert not any(c["url"].endswith("/drafts/send") for c in calls)

        sent = json.loads(await execute_tool(
            ctx, "mail_send", '{"draft_id": "GDRAFT-1", "confirmed": true}'
        ))
        assert sent["status"] == "sent"
        assert sent["message_id"] == "GM-SENT-1"
        assert any(c["url"].endswith("/drafts/send") for c in calls)
    mail.set_mail_transport(None)
