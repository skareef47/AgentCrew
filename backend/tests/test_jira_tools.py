"""Jira tools: real API calls through a fake transport.

Covers listing projects, JQL search, reading an issue (ADF description and
transitions), creating an issue, commenting, moving status, and the honest
error when Jira is not connected.
"""
import json
import uuid

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.tools import ToolContext, execute_tool
from app.integrations import jira
from app.models.integration import Integration, IntegrationStatus, IntegrationAuthKind
from app.models.workspace import WorkspaceMember
from app.security.secrets import encrypt_credentials

from tests.test_agents import make_workspace

CLOUD = "cloud-123"
PREFIX = f"/ex/jira/{CLOUD}/rest/api/3"


def adf(*paragraphs: str) -> dict:
    return {
        "type": "doc", "version": 1,
        "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": p}] + [{"type": "text", "text": "\n"}]}
            for p in paragraphs
        ],
    }


def jira_transport(calls: list, *, status_override: int | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append({
            "method": request.method,
            "url": str(request.url),
            "path": request.url.path,
            "body": request.content.decode("utf-8") if request.content else "",
        })
        if status_override:
            return httpx.Response(status_override, json={"errorMessages": ["denied"]})
        assert request.headers.get("Authorization") == "Bearer test-token"
        assert CLOUD in request.url.path, "call must go through the site's cloud id"
        path = request.url.path
        if path == f"{PREFIX}/project":
            return httpx.Response(200, json=[
                {"key": "SAM1", "id": "10000", "name": "Billing System Dev",
                 "projectTypeKey": "software",
                 "self": f"https://api.atlassian.com{PREFIX}/project/10000"},
            ])
        if path == f"{PREFIX}/search/jql":
            return httpx.Response(200, json={"issues": [
                {"id": "10012", "key": "KAN-3",
                 "self": f"https://api.atlassian.com{PREFIX}/issue/10012",
                 "fields": {"summary": "Subtask 2.1", "status": {"name": "To Do"},
                            "issuetype": {"name": "Subtask"}, "assignee": {"displayName": "Sam"},
                            "priority": {"name": "High"}, "updated": "2026-12-01T10:00:00Z"}},
            ]})
        if path in (f"{PREFIX}/issue/10012", f"{PREFIX}/issue/KAN-3") and request.method == "GET":
            return httpx.Response(200, json={
                "id": "10012", "key": "KAN-3",
                "self": f"https://api.atlassian.com{PREFIX}/issue/10012",
                "fields": {"summary": "Subtask 2.1", "status": {"name": "To Do"},
                           "issuetype": {"name": "Subtask"}, "assignee": {"displayName": "Sam"},
                           "priority": {"name": "High"}, "updated": "2026-12-01T10:00:00Z",
                           "description": adf("First line", "Second line"),
                           "reporter": {"displayName": "Lee"}, "created": "2026-11-01T09:00:00Z",
                           "labels": ["backend"],
                           "comment": {"comments": [
                               {"author": {"displayName": "Lee"}, "body": adf("Looks fine"),
                                "created": "2026-11-02T09:00:00Z"},
                           ]}},
            })
        if path == f"{PREFIX}/issue/10012/transitions" and request.method == "GET":
            return httpx.Response(200, json={"transitions": [
                {"id": "21", "name": "Start progress", "to": {"name": "In Progress"}},
                {"id": "31", "name": "Done", "to": {"name": "Done"}},
            ]})
        if path == f"{PREFIX}/issue" and request.method == "POST":
            payload = json.loads(request.content)
            fields = payload["fields"]
            assert fields["project"] == {"key": "SAM1"}
            assert fields["summary"] == "Write tests"
            assert fields["issuetype"] == {"name": "Task"}
            assert fields["description"]["content"], "description must be ADF"
            return httpx.Response(201, json={
                "id": "10099", "key": "SAM1-7",
                "self": f"https://api.atlassian.com{PREFIX}/issue/10099",
            })
        if path == f"{PREFIX}/issue/KAN-3/comment" and request.method == "POST":
            payload = json.loads(request.content)
            assert payload["body"]["type"] == "doc"
            return httpx.Response(201, json={"id": "20001"})
        if path == f"{PREFIX}/issue/10012/transitions" and request.method == "POST":
            payload = json.loads(request.content)
            assert payload["transition"]["id"] == "21"
            return httpx.Response(204)
        return httpx.Response(404, json={"errorMessages": [f"unexpected {request.method} {path}"]})

    return httpx.MockTransport(handler)


async def connect_jira(db_engine, ws_id: str) -> None:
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
            provider="jira",
            display_name="Jira",
            account_label="agentarena-workspace",
            auth_kind=IntegrationAuthKind.OAUTH2,
            status=IntegrationStatus.CONNECTED,
            config={"cloud_id": CLOUD, "site_url": "https://agentarena-workspace.atlassian.net"},
            encrypted_credentials=encrypt_credentials({"access_token": "test-token"}),
            credential_hint="test",
            connected_by_id=user_id,
        ))
        await db.commit()


@pytest.fixture(autouse=True)
def _clear_transport():
    yield
    jira.set_jira_transport(None)


@pytest.mark.asyncio
async def test_jira_tools_require_a_connection(client, db_engine):
    ws = await make_workspace(client)
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())
        out = json.loads(await execute_tool(ctx, "jira_projects", "{}"))
        assert "No connected Jira integration" in out["error"]


@pytest.mark.asyncio
async def test_jira_projects_and_search(client, db_engine):
    ws = await make_workspace(client)
    await connect_jira(db_engine, ws["id"])
    calls: list = []
    jira.set_jira_transport(jira_transport(calls))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())
        projects = json.loads(await execute_tool(ctx, "jira_projects", "{}"))
        assert projects["count"] == 1
        assert projects["projects"][0]["key"] == "SAM1"

        found = json.loads(await execute_tool(
            ctx, "jira_search", json.dumps({"jql": "project = SAM1", "limit": 5})
        ))
        assert found["count"] == 1
        issue = found["issues"][0]
        assert issue["key"] == "KAN-3"
        assert issue["status"] == "To Do"
        assert issue["assignee"] == "Sam"
        assert issue["url"].endswith("/browse/KAN-3")


@pytest.mark.asyncio
async def test_jira_read_issue_description_comments_and_transitions(client, db_engine):
    ws = await make_workspace(client)
    await connect_jira(db_engine, ws["id"])
    jira.set_jira_transport(jira_transport([]))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())
        out = json.loads(await execute_tool(ctx, "jira_read", json.dumps({"key": "KAN-3"})))
        assert out["key"] == "KAN-3"
        assert "First line" in out["description"]
        assert "Second line" in out["description"]
        assert out["comments"][0]["author"] == "Lee"
        assert "Looks fine" in out["comments"][0]["body"]
        assert out["transitions"] == ["Start progress", "Done"]


@pytest.mark.asyncio
async def test_jira_create_issue_and_comment(client, db_engine):
    ws = await make_workspace(client)
    await connect_jira(db_engine, ws["id"])
    jira.set_jira_transport(jira_transport([]))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())
        created = json.loads(await execute_tool(ctx, "jira_create_issue", json.dumps({
            "project_key": "SAM1", "summary": "Write tests",
            "description": "Line one\nLine two", "issue_type": "Task", "priority": "High",
        })))
        assert created["key"] == "SAM1-7"
        assert created["url"].endswith("/browse/SAM1-7")

        note = json.loads(await execute_tool(
            ctx, "jira_comment", json.dumps({"key": "KAN-3", "body": "On it"})
        ))
        assert note["id"] == "20001"


@pytest.mark.asyncio
async def test_jira_transition_uses_the_issue_transition_id(client, db_engine):
    ws = await make_workspace(client)
    await connect_jira(db_engine, ws["id"])
    jira.set_jira_transport(jira_transport([]))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())
        moved = json.loads(await execute_tool(
            ctx, "jira_transition", json.dumps({"key": "KAN-3", "status": "In Progress"})
        ))
        assert moved["status"] == "In Progress"

        missing = json.loads(await execute_tool(
            ctx, "jira_transition", json.dumps({"key": "KAN-3", "status": "Blocked"})
        ))
        assert "Available:" in missing["error"]


@pytest.mark.asyncio
async def test_jira_permission_error_is_honest(client, db_engine):
    ws = await make_workspace(client)
    await connect_jira(db_engine, ws["id"])
    jira.set_jira_transport(jira_transport([], status_override=403))

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        ctx = ToolContext(db, uuid.UUID(ws["id"]), uuid.uuid4())
        out = json.loads(await execute_tool(ctx, "jira_projects", "{}"))
        assert "lacks permission" in out["error"]
