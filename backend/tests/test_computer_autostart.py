"""Agent computer auto-start: browser tools start the agent's computer.

The Browser Use client is faked at the provider boundary (MockTransport-style
stub object) — no live calls, no billing. The engine, tools, service, and API
all execute for real against the test DB.
"""
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents import computer_drive, tools as tools_module
from app.agents.llm import ChatMessage, ChatResult, FakeLLMClient, set_fake_llm_client
from app.models.computer import AgentComputer
from app.models.workspace import User, Workspace, WorkspaceMember, WorkspaceRole
from app.services import computer_service as svc

from tests.test_agents import make_agent, make_channel, make_workspace, result, wait_for


class FakeBrowserUseClient:
    """Records calls; create returns an active session with a fake CDP URL."""

    created: list[dict] = []
    stopped: list[str] = []

    @property
    def configured(self) -> bool:
        return True

    async def create_session(self, metadata=None, timeout_minutes=None):
        self.created.append(dict(metadata or {}))
        return {
            "id": f"fake-session-{len(self.created)}",
            "cdpUrl": "wss://fake-cdp.invalid/devtools/page/1",
            "liveUrl": "https://live.fake.invalid/view",
            "status": "active",
        }

    async def get_session(self, session_id):
        return {"id": session_id, "status": "active", "liveUrl": "https://live.fake.invalid/view"}

    async def stop_session(self, session_id):
        self.stopped.append(session_id)
        return {"id": session_id, "status": "stopped"}


@pytest.fixture
def fake_browser(monkeypatch):
    FakeBrowserUseClient.created = []
    FakeBrowserUseClient.stopped = []
    client = FakeBrowserUseClient()
    monkeypatch.setattr(svc, "_client", lambda: client)
    # Encryption must be "configured" for the start path.
    from app.security import secrets as crypto

    monkeypatch.setattr(crypto, "encryption_configured", lambda: True)
    monkeypatch.setattr(
        crypto,
        "encrypt_credentials",
        lambda creds: "enc:" + str(creds.get("cdp_url", "")),
    )
    monkeypatch.setattr(
        crypto,
        "decrypt_credentials",
        lambda enc: {"cdp_url": enc[4:] if enc.startswith("enc:") else ""},
    )
    yield client


async def _drive_session(db):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    factory = async_sessionmaker(db.bind, class_=AsyncSession, expire_on_commit=False)
    return factory


async def find_run(client, ws_id, agent_id):
    r = await client.get(f"/api/v1/workspaces/{ws_id}/agent-runs?limit=5")
    assert r.status_code == 200, r.text
    data = r.json()
    items = data.get("items") if isinstance(data, dict) else data
    mine = [i for i in (items or []) if str(i.get("agent_id")) == str(agent_id)]
    return mine[0] if mine else None


async def wait_run_done(client, ws_id, agent_id):
    import asyncio

    deadline = asyncio.get_event_loop().time() + 15
    last = None
    while asyncio.get_event_loop().time() < deadline:
        run = await find_run(client, ws_id, agent_id)
        if run:
            last = run
            if run["status"] in ("succeeded", "failed", "cancelled"):
                return run
        await asyncio.sleep(0.1)
    raise AssertionError(f"run never finished; last={last}")


@pytest.mark.asyncio
async def test_browser_tool_autostarts_computer(client, db_engine, fake_browser, monkeypatch):
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="BrowserBot")
    channel = await make_channel(client, ws["id"])

    # Drive the real CDP layer with a fake: navigate succeeds without network.
    async def fake_navigate(ctx, cdp, args):
        return {"ok": True, "url": args.get("url"), "title": "Example Domain"}

    monkeypatch.setattr(computer_drive, "browser_navigate", fake_navigate)

    def tool_round(req):
        tool_calls = [
            {"id": "c1", "name": "browser_navigate", "arguments": '{"url": "https://example.com"}'}
        ]
        return result(tool_calls=tool_calls)

    set_fake_llm_client(
        FakeLLMClient([tool_round, result("The page title is Example Domain.")])
    )

    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages",
        json={"body": f"@{agent['slug']} open https://example.com and tell me the title"},
    )
    assert r.status_code == 201, r.text

    run = await wait_run_done(client, ws["id"], agent["id"])
    assert run["status"] == "succeeded", run
    assert "browser_navigate" in (run.get("tools_used") or [])

    # The computer was auto-started exactly once...
    assert len(FakeBrowserUseClient.created) == 1
    assert FakeBrowserUseClient.created[0].get("agentcrew_started_by") == "agent"

    # ...and auto-stopped when the run ended (no idle billing).
    assert len(FakeBrowserUseClient.stopped) == 1

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        comp = (await db.execute(select(AgentComputer))).scalars().first()
        assert comp is not None
        assert comp.started_by == "agent"
        assert comp.status.value == "stopped"
        assert not comp.cdp_url_encrypted


@pytest.mark.asyncio
async def test_autostart_off_blocks_tool(client, db_engine, fake_browser, monkeypatch):
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="BrowserBot")

    # Manager turns auto-start off for this workspace.
    r = await client.put(
        f"/api/v1/workspaces/{ws['id']}/computer-autostart",
        json={"auto_start_computers": False},
    )
    assert r.status_code == 200, r.text
    assert r.json()["auto_start_computers"] is False

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        creator = (
            await db.execute(
                select(User).join(WorkspaceMember).where(WorkspaceMember.workspace_id == uuid.UUID(ws["id"]))
            )
        ).scalars().first()
        ctx = tools_module.ToolContext(
            db, uuid.UUID(ws["id"]), creator.id, agent_id=uuid.UUID(agent["id"])
        )
        out = await tools_module.execute_tool(ctx, "browser_navigate", '{"url": "https://example.com"}')
        import json

        parsed = json.loads(out)
        assert "auto-start is off" in parsed.get("error", "")

    assert FakeBrowserUseClient.created == []  # nothing was started/billed


@pytest.mark.asyncio
async def test_autostart_setting_permissions(client, db_engine, fake_browser):
    ws = await make_workspace(client)

    # Default: env default is on -> policy reads True.
    r = await client.get(f"/api/v1/workspaces/{ws['id']}/computer-autostart")
    assert r.status_code == 200, r.text
    assert r.json()["auto_start_computers"] is True

    # Non-member gets 403 on read (backend authorization, not frontend).
    other = await make_workspace(client, "OtherWS")
    r = await client.get(f"/api/v1/workspaces/{other['id']}/computer-autostart")
    assert r.status_code == 200  # caller is a member of their own workspace
    r = await client.get(f"/api/v1/workspaces/{uuid.uuid4()}/computer-autostart")
    assert r.status_code in (403, 404)

    # Member (not Manager) cannot change it — verify at the service layer.
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        member_user = User(external_id="ext-member", email="member@test.local", display_name="M")
        db.add(member_user)
        await db.flush()
        db.add(
            WorkspaceMember(
                workspace_id=uuid.UUID(ws["id"]), user_id=member_user.id, role=WorkspaceRole.MEMBER
            )
        )
        await db.commit()
        await db.refresh(member_user)
        with pytest.raises(Exception) as excinfo:
            await svc.set_auto_start_setting(db, uuid.UUID(ws["id"]), member_user, False)
        assert getattr(excinfo.value, "status_code", None) == 403


@pytest.mark.asyncio
async def test_manager_started_computer_not_autostopped(client, db_engine, fake_browser, monkeypatch):
    """A computer started via panel Allow (started_by=manager) must survive run end."""
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="BrowserBot")
    channel = await make_channel(client, ws["id"])

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        creator = (
            await db.execute(
                select(User).join(WorkspaceMember).where(WorkspaceMember.workspace_id == uuid.UUID(ws["id"]))
            )
        ).scalars().first()
        comp = await svc.start_agent_computer_internal(
            db, uuid.UUID(ws["id"]), uuid.UUID(agent["id"]), creator.id, started_by="manager"
        )
        assert comp.started_by == "manager"

    FakeBrowserUseClient.stopped = []

    async def fake_navigate(ctx, cdp, args):
        return {"ok": True, "url": args.get("url"), "title": "Example Domain"}

    monkeypatch.setattr(computer_drive, "browser_navigate", fake_navigate)

    def tool_round(req):
        return result(
            tool_calls=[
                {"id": "c1", "name": "browser_navigate", "arguments": '{"url": "https://example.com"}'}
            ]
        )

    set_fake_llm_client(FakeLLMClient([tool_round, result("done browsing")]))
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages",
        json={"body": f"@{agent['slug']} open https://example.com"},
    )
    assert r.status_code == 201, r.text
    run = await wait_run_done(client, ws["id"], agent["id"])
    assert run["status"] == "succeeded", run
    assert FakeBrowserUseClient.stopped == []  # manager computer left running
    assert len(FakeBrowserUseClient.created) == 1  # only the manual start
