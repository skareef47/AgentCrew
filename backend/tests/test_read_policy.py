"""Read policy for the two workspace roles.

Manager: sees the audit log and every agent run.
Member:  sees neither the audit log nor another member's run; their own runs
         stay readable. Pinned items and threads stay open to channel members.
"""
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.llm import ChatMessage, ChatResult, FakeLLMClient, set_fake_llm_client
from app.models.workspace import User, WorkspaceMember, WorkspaceRole


def result(content=""):
    return ChatResult(
        message=ChatMessage(role="assistant", content=content),
        provider="fake",
        model="fake-model",
        input_tokens=1,
        output_tokens=1,
        latency_ms=1,
    )


@pytest.fixture(autouse=True)
def _clear_fake():
    yield
    set_fake_llm_client(None)


async def make_workspace(client, name="Policy"):
    r = await client.post("/api/v1/workspaces", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()


async def make_agent(client, ws_id, name="Helper"):
    r = await client.post(
        f"/api/v1/workspaces/{ws_id}/agents",
        json={"name": name, "system_prompt": f"You are {name}.", "tools": []},
    )
    assert r.status_code == 201, r.text
    return r.json()


async def make_channel(client, ws_id):
    r = await client.post(f"/api/v1/workspaces/{ws_id}/channels", json={"name": "general"})
    assert r.status_code == 201, r.text
    return r.json()


async def make_member(db_engine, ws_id, external_id="member-a"):
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        user = (await db.execute(select(User).where(User.external_id == external_id))).scalar_one_or_none()
        if user is None:
            user = User(external_id=external_id, email=f"{external_id}@x.test", display_name="Member A")
            db.add(user)
            await db.flush()
        db.add(
            WorkspaceMember(workspace_id=uuid.UUID(ws_id), user_id=user.id, role=WorkspaceRole.MEMBER, preferences={})
        )
        await db.commit()
        return user


async def test_member_cannot_read_audit_log(client, db_engine):
    ws = await make_workspace(client)
    member = await make_member(db_engine, ws["id"])

    # The manager (default caller) may read the audit log.
    assert (await client.get(f"/api/v1/workspaces/{ws['id']}/activity")).status_code == 200

    from app.main import app
    from app.security import identity

    async def as_member():
        return member

    app.dependency_overrides[identity.get_current_user] = as_member
    try:
        r = await client.get(f"/api/v1/workspaces/{ws['id']}/activity")
        assert r.status_code == 403, r.text
    finally:
        app.dependency_overrides.clear()


async def test_member_sees_only_their_own_runs(client, db_engine):
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"])
    channel = await make_channel(client, ws["id"])
    base = f"/api/v1/workspaces/{ws['id']}"
    await client.post(
        f"{base}/conversations/{channel['id']}/agents",
        json={"agent_id": agent["id"], "respond_mode": "mention"},
    )
    fake = FakeLLMClient([result("one"), result("two")])
    set_fake_llm_client(fake)
    # A run started by the manager.
    await client.post(
        f"{base}/conversations/{channel['id']}/messages", json={"body": "@helper manager question"}
    )
    member = await make_member(db_engine, ws["id"])

    from app.main import app
    from app.security import identity

    async def as_member():
        return member

    app.dependency_overrides[identity.get_current_user] = as_member
    try:
        joined = await client.post(f"{base}/channels/{channel['id']}/join")
        assert joined.status_code in (200, 201), joined.text
        # A run started by the member, under the member's identity.
        r = await client.post(
            f"{base}/conversations/{channel['id']}/messages",
            json={"body": "@helper member question"},
        )
        assert r.status_code == 201, r.text
        listed = (await client.get(f"{base}/agent-runs")).json()
        assert listed, "the member's own run must be listed"
        for run in listed:
            assert run["created_by_id"] == str(member.id)
    finally:
        app.dependency_overrides.clear()

    # The manager sees both runs and can open either one.
    manager_runs = (await client.get(f"{base}/agent-runs")).json()
    assert len(manager_runs) == 2

    member_run_id = [r["id"] for r in manager_runs if r["created_by_id"] == str(member.id)][0]
    manager_run_id = [r["id"] for r in manager_runs if r["created_by_id"] != str(member.id)][0]

    app.dependency_overrides[identity.get_current_user] = as_member
    try:
        assert (await client.get(f"{base}/agent-runs/{member_run_id}")).status_code == 200
        denied = await client.get(f"{base}/agent-runs/{manager_run_id}")
        assert denied.status_code == 403, denied.text
    finally:
        app.dependency_overrides.clear()
