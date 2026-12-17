"""Notion tools: real API calls through a fake transport.

Covers search, reading a page's blocks, creating pages (with nested
markdown), appending content, creating a database with rows, and the honest
error when Notion is not connected.
"""
import json
import uuid

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.tools import ToolContext, execute_tool
from app.integrations import notion
from app.models.integration import Integration, IntegrationStatus, IntegrationAuthKind
from app.models.workspace import WorkspaceMember
from app.security.secrets import encrypt_credentials

from tests.test_agents import make_workspace


def notion_transport(calls: list, *, status_override: int | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append({
            "method": request.method,
            "url": str(request.url),
            "path": request.url.path,
            "body": request.content.decode("utf-8") if request.content else "",
        })
        if status_override:
            return httpx.Response(status_override, json={"message": "denied"})
        assert request.headers.get("Notion-Version") == notion.NOTION_VERSION
        assert request.headers.get("Authorization") == "Bearer test-token"
        path = request.url.path
        if path.endswith("/v1/search"):
            return httpx.Response(200, json={"results": [
                {"object": "page", "id": "PAGE1", "url": "https://notion.so/p1",
                 "last_edited_time": "2026-03-01T10:00:00Z",
                 "properties": {"Name": {"type": "title", "title": [{"plain_text": "Roadmap"}]}}},
                {"object": "database", "id": "DB1", "url": "https://notion.so/d1",
                 "title": [{"plain_text": "Tracker"}]},
            ]})
        if path == "/v1/pages/PAGE1" and request.method == "GET":
            return httpx.Response(200, json={
                "id": "PAGE1", "url": "https://notion.so/p1",
                "properties": {"Name": {"type": "title", "title": [{"plain_text": "Roadmap"}]},
                               "Status": {"type": "select", "select": {"name": "Active"}}},
            })
        if path == "/v1/blocks/PAGE1/children":
            if request.method == "PATCH":
                return httpx.Response(200, json={"results": []})
            return httpx.Response(200, json={"results": [
                {"id": "B1", "type": "heading_2", "heading_2": {"rich_text": [{"plain_text": "Q3 goals"}]}},
                {"id": "B2", "type": "bulleted_list_item",
                 "bulleted_list_item": {"rich_text": [{"plain_text": "Ship the beta"}]}},
            ], "has_more": False})
        if path == "/v1/pages" and request.method == "POST":
            payload = json.loads(request.content)
            assert payload["parent"]
            return httpx.Response(200, json={"id": "NEWPAGE", "url": "https://notion.so/new"})
        if path == "/v1/blocks/NEWPAGE/children":
            return httpx.Response(200, json={"results": []})
        if path == "/v1/databases" and request.method == "POST":
            payload = json.loads(request.content)
            assert payload["properties"]["Name"] == {"title": {}}
            assert "Stage" in payload["properties"]
            return httpx.Response(200, json={"id": "NEWDB", "url": "https://notion.so/newdb"})
        return httpx.Response(404, json={"message": f"unexpected {request.method} {path}"})

    return httpx.MockTransport(handler)


async def connect_notion(db_engine, ws_id: str) -> None:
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
            provider="notion",
            display_name="Notion",
            account_label="Agentcrew",
            auth_kind=IntegrationAuthKind.OAUTH2,
            status=IntegrationStatus.CONNECTED,
            encrypted_credentials=encrypt_credentials({"access_token": "test-token"}),
            credential_hint="test",
            connected_by_id=user_id,
        ))
        await db.commit()


@pytest.fixture(autouse=True)
def _clear_transport():
    yield
    notion.set_notion_transport(None)


@pytest.mark.asyncio
async def test_notion_tools_require_a_connection(client, db_engine):
    ws = await make_workspace(client)
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())
        out = json.loads(await execute_tool(ctx, "notion_search", '{"query": "roadmap"}'))
        assert "No connected Notion" in out["error"]


@pytest.mark.asyncio
async def test_notion_search_and_read(client, db_engine):
    ws = await make_workspace(client)
    await connect_notion(db_engine, ws["id"])
    calls: list = []
    notion.set_notion_transport(notion_transport(calls))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())

        found = json.loads(await execute_tool(ctx, "notion_search", '{"query": "road"}'))
        assert found["count"] == 2
        assert found["results"][0]["title"] == "Roadmap"
        assert found["results"][1]["type"] == "database"

        page = json.loads(await execute_tool(ctx, "notion_read", '{"page_id": "PAGE1"}'))
        assert page["title"] == "Roadmap"
        assert page["properties"]["Status"] == "Active"
        assert "## Q3 goals" in page["text"]
        assert "- Ship the beta" in page["text"]


@pytest.mark.asyncio
async def test_notion_create_page_with_nested_markdown(client, db_engine):
    ws = await make_workspace(client)
    await connect_notion(db_engine, ws["id"])
    calls: list = []
    notion.set_notion_transport(notion_transport(calls))

    md = "# Plan\n\n- Step one\n  - Nested detail\n\n1. First\n"
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())
        out = json.loads(await execute_tool(
            ctx, "notion_create_page",
            json.dumps({"title": "Plan", "markdown": md, "parent_page_id": "PAGE1"}),
        ))
        assert out["id"] == "NEWPAGE"
        assert out["blocks_added"] == 4

    create = next(c for c in calls if c["path"] == "/v1/pages" and c["method"] == "POST")
    payload = json.loads(create["body"])
    assert payload["parent"] == {"page_id": "PAGE1"}
    blocks = payload["children"]
    assert blocks[0]["type"] == "heading_1"
    assert blocks[1]["type"] == "bulleted_list_item"
    assert blocks[1]["bulleted_list_item"]["children"][0]["type"] == "bulleted_list_item"
    assert blocks[2]["type"] == "numbered_list_item"


@pytest.mark.asyncio
async def test_notion_append_and_create_database(client, db_engine):
    ws = await make_workspace(client)
    await connect_notion(db_engine, ws["id"])
    calls: list = []
    notion.set_notion_transport(notion_transport(calls))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())

        added = json.loads(await execute_tool(
            ctx, "notion_append", json.dumps({"page_id": "PAGE1", "markdown": "- new item"}),
        ))
        assert added["blocks_added"] == 1

        db_out = json.loads(await execute_tool(
            ctx, "notion_create_database",
            json.dumps({
                "title": "Tracker",
                "parent_page_id": "PAGE1",
                "properties": [
                    {"name": "Name", "type": "rich_text"},
                    {"name": "Stage", "type": "select", "options": ["Todo", "Done"]},
                ],
                "rows": [{"Name": "Write spec", "Stage": "Todo"}],
            }),
        ))
        assert db_out["id"] == "NEWDB"
        assert db_out["rows_added"] == 1

    database = next(c for c in calls if c["path"] == "/v1/databases")
    payload = json.loads(database["body"])
    assert payload["properties"]["Stage"]["select"]["options"][0]["name"] == "Todo"
    row = next(c for c in calls if c["path"] == "/v1/pages" and "Write spec" in c["body"])
    row_payload = json.loads(row["body"])
    assert row_payload["parent"] == {"database_id": "NEWDB"}
    assert row_payload["properties"]["Stage"] == {"select": {"name": "Todo"}}


@pytest.mark.asyncio
async def test_notion_permission_error_is_honest(client, db_engine):
    ws = await make_workspace(client)
    await connect_notion(db_engine, ws["id"])
    notion.set_notion_transport(notion_transport([], status_override=403))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())
        out = json.loads(await execute_tool(ctx, "notion_search", '{"query": "x"}'))
        assert "share the page" in out["error"]
