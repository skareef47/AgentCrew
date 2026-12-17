"""Confluence tools: real API calls through a fake transport.

Covers CQL search, reading a page body (storage HTML -> text), the honest
read-only refusal for writes, an honest not-connected error, and write success
when the credential carries a write scope.
"""
import json
import uuid

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.tools import ToolContext, execute_tool
from app.integrations import confluence
from app.models.integration import Integration, IntegrationStatus, IntegrationAuthKind
from app.models.workspace import WorkspaceMember
from app.security.secrets import encrypt_credentials

from tests.test_agents import make_workspace

CLOUD = "cloud-789"
PREFIX = f"/ex/confluence/{CLOUD}/wiki/rest/api"
SITE = "https://agentarena-workspace.atlassian.net"

READ_SCOPES = ["read:confluence-content.all", "search:confluence", "read:confluence-user"]
WRITE_SCOPES = READ_SCOPES + ["write:confluence-content"]

STORAGE = (
    "<h1>Decision</h1><p>We chose option B.</p>"
    "<ul><li>Fast</li><li>Cheap</li></ul>"
    "<table><tr><th>Owner</th><td>Sam</td></tr></table>"
)


def confluence_transport(calls: list, *, status_override: int | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append({"method": request.method, "path": request.url.path,
                      "params": dict(request.url.params),
                      "body": request.content.decode("utf-8") if request.content else ""})
        if status_override:
            return httpx.Response(status_override, json={"message": "denied"})
        assert request.headers.get("Authorization") == "Bearer test-token"
        assert CLOUD in request.url.path
        path = request.url.path
        if path == f"{PREFIX}/content/search":
            cql = request.url.params.get("cql") or ""
            if cql.startswith("id ="):
                return httpx.Response(200, json={"size": 1, "results": [{
                    "id": "164022", "type": "page", "status": "current",
                    "title": "Decision doc", "space": {"key": "SD"},
                    "version": {"number": 3},
                    "body": {"storage": {"value": STORAGE}},
                    "_links": {"webui": "/spaces/SD/pages/164022/Decision+doc"},
                }]})
            return httpx.Response(200, json={"size": 1, "results": [{
                "id": "164022", "type": "page", "status": "current",
                "title": "Decision doc", "space": {"key": "SD"},
                "version": {"number": 3},
                "_links": {"webui": "/spaces/SD/pages/164022/Decision+doc"},
            }]})
        if path == f"{PREFIX}/content" and request.method == "POST":
            payload = json.loads(request.content)
            assert payload["space"] == {"key": "SD"}
            assert "<h1>" in payload["body"]["storage"]["value"]
            return httpx.Response(200, json={
                "id": "165000", "title": payload["title"],
                "_links": {"webui": "/spaces/SD/pages/165000/New"},
            })
        return httpx.Response(404, json={"message": f"unexpected {request.method} {path}"})

    return httpx.MockTransport(handler)


async def connect_confluence(db_engine, ws_id: str, scopes: list[str]) -> None:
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
            provider="confluence",
            display_name="Confluence",
            account_label="agentarena-workspace",
            auth_kind=IntegrationAuthKind.OAUTH2,
            status=IntegrationStatus.CONNECTED,
            scopes=scopes,
            config={"cloud_id": CLOUD, "site_url": SITE},
            encrypted_credentials=encrypt_credentials({"access_token": "test-token"}),
            credential_hint="test",
            connected_by_id=user_id,
        ))
        await db.commit()


@pytest.fixture(autouse=True)
def _clear_transport():
    yield
    confluence.set_confluence_transport(None)


@pytest.mark.asyncio
async def test_confluence_tools_require_a_connection(client, db_engine):
    ws = await make_workspace(client)
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())
        out = json.loads(await execute_tool(ctx, "confluence_search", "{}"))
        assert "No connected Confluence integration" in out["error"]


@pytest.mark.asyncio
async def test_confluence_search_and_read(client, db_engine):
    ws = await make_workspace(client)
    await connect_confluence(db_engine, ws["id"], READ_SCOPES)
    calls: list = []
    confluence.set_confluence_transport(confluence_transport(calls))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())
        found = json.loads(await execute_tool(
            ctx, "confluence_search", json.dumps({"cql": "type=page", "limit": 5})
        ))
        assert found["count"] == 1
        page = found["pages"][0]
        assert page["title"] == "Decision doc"
        assert page["space"] == "SD"
        assert page["url"] == f"{SITE}/wiki/spaces/SD/pages/164022/Decision+doc"

        read = json.loads(await execute_tool(
            ctx, "confluence_read", json.dumps({"page_id": "164022"})
        ))
        assert read["id"] == "164022"
        text = read["text"]
        assert "# Decision" in text
        assert "We chose option B." in text
        assert "- Fast" in text
        assert "Owner" in text and "Sam" in text


@pytest.mark.asyncio
async def test_confluence_write_is_refused_honestly_when_read_only(client, db_engine):
    ws = await make_workspace(client)
    await connect_confluence(db_engine, ws["id"], READ_SCOPES)
    calls: list = []
    confluence.set_confluence_transport(confluence_transport(calls))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())
        out = json.loads(await execute_tool(ctx, "confluence_create_page", json.dumps({
            "space_key": "SD", "title": "New", "markdown": "# Hi",
        })))
        assert "read-only" in out["error"]
        assert "write:confluence-content" in out["error"]
        # No create request must have been attempted.
        assert not any(c["method"] == "POST" for c in calls)


@pytest.mark.asyncio
async def test_confluence_create_page_when_write_scope_present(client, db_engine):
    ws = await make_workspace(client)
    await connect_confluence(db_engine, ws["id"], WRITE_SCOPES)
    confluence.set_confluence_transport(confluence_transport([]))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())
        out = json.loads(await execute_tool(ctx, "confluence_create_page", json.dumps({
            "space_key": "SD", "title": "New page", "markdown": "# Heading\n\n- item\n",
        })))
        assert out["id"] == "165000"
        assert out["url"] == f"{SITE}/wiki/spaces/SD/pages/165000/New"


@pytest.mark.asyncio
async def test_confluence_scope_error_is_honest(client, db_engine):
    ws = await make_workspace(client)
    await connect_confluence(db_engine, ws["id"], READ_SCOPES)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"code": 401, "message": "Unauthorized; scope does not match"})

    confluence.set_confluence_transport(httpx.MockTransport(handler))
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())
        out = json.loads(await execute_tool(ctx, "confluence_search", "{}"))
        assert "scopes do not allow" in out["error"]
