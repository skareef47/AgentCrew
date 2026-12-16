"""Drive tools: Google Drive via a fake transport (real request code runs).

Covers search, reading a Google Doc (exported as text) and creating a file,
plus honest errors when Drive is not connected.
"""
import json
import uuid

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.tools import ToolContext, execute_tool
from app.integrations import drive
from app.models.integration import Integration, IntegrationStatus, IntegrationAuthKind
from app.models.workspace import WorkspaceMember
from app.security.secrets import encrypt_credentials

from tests.test_agents import make_workspace

DOC_MIME = "application/vnd.google-apps.document"


def drive_transport(calls: list, *, status_override: int | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append({"method": request.method, "url": str(request.url)})
        if status_override:
            return httpx.Response(status_override, text="denied")
        path = request.url.path
        if path.endswith("/files") and request.method == "GET":
            assert "trashed = false" in request.url.params.get("q", "")
            return httpx.Response(200, json={"files": [
                {"id": "F1", "name": "Roadmap", "mimeType": DOC_MIME,
                 "modifiedTime": "2026-02-01T10:00:00Z",
                 "owners": [{"emailAddress": "me@acme.com"}], "webViewLink": "https://docs.google.com/d/F1"},
            ]})
        if "/files/F1/export" in path:
            return httpx.Response(200, text="Roadmap: launch in Q3.")
        if path.endswith("/files/F1"):
            return httpx.Response(200, json={
                "id": "F1", "name": "Roadmap", "mimeType": DOC_MIME,
                "modifiedTime": "2026-02-01T10:00:00Z",
                "owners": [{"emailAddress": "me@acme.com"}],
                "webViewLink": "https://docs.google.com/d/F1",
            })
        if "/upload/drive/v3/files" in path and request.method == "POST":
            assert b'"name": "notes.md"' in request.content
            assert b"Notes body." in request.content
            return httpx.Response(200, json={
                "id": "NEW1", "name": "notes.md", "mimeType": "text/markdown",
                "webViewLink": "https://drive.google.com/file/d/NEW1",
            })
        return httpx.Response(404, text=f"unexpected {request.method} {path}")

    return httpx.MockTransport(handler)


async def connect_drive(db_engine, ws_id: str) -> None:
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
            provider="google_drive",
            display_name="Google Drive",
            account_label="me@acme.com",
            auth_kind=IntegrationAuthKind.OAUTH2,
            status=IntegrationStatus.CONNECTED,
            scopes=["drive.readonly", "drive.file"],
            encrypted_credentials=encrypt_credentials({"access_token": "test-token"}),
            credential_hint="test",
            connected_by_id=user_id,
        ))
        await db.commit()


@pytest.fixture(autouse=True)
def _clear_transport():
    yield
    drive.set_drive_transport(None)


@pytest.mark.asyncio
async def test_drive_tools_require_a_connection(client, db_engine):
    ws = await make_workspace(client)
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())
        out = json.loads(await execute_tool(ctx, "drive_search", '{"query": "roadmap"}'))
        assert "No connected Google Drive" in out["error"]


@pytest.mark.asyncio
async def test_drive_search_read_doc_and_create(client, db_engine):
    ws = await make_workspace(client)
    await connect_drive(db_engine, ws["id"])
    calls: list = []
    drive.set_drive_transport(drive_transport(calls))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())

        found = json.loads(await execute_tool(ctx, "drive_search", '{"query": "roadmap"}'))
        assert found["count"] == 1
        assert found["files"][0]["name"] == "Roadmap"

        doc = json.loads(await execute_tool(ctx, "drive_read", '{"file_id": "F1"}'))
        assert "launch in Q3" in doc["text"]
        assert doc["exported_as"] == "text/plain"
        assert any("/export" in c["url"] for c in calls)

        created = json.loads(await execute_tool(
            ctx, "drive_create", '{"name": "notes.md", "content": "Notes body.", "mime_type": "text/markdown"}'
        ))
        assert created["id"] == "NEW1"
        assert any("upload/drive/v3/files" in c["url"] for c in calls)


@pytest.mark.asyncio
async def test_drive_permission_error_is_honest(client, db_engine):
    ws = await make_workspace(client)
    await connect_drive(db_engine, ws["id"])
    drive.set_drive_transport(drive_transport([], status_override=403))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())
        out = json.loads(await execute_tool(ctx, "drive_search", '{"query": "x"}'))
        assert "permission" in out["error"].lower()
