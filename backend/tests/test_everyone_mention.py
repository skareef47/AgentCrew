"""@everyone mentions: one tag wakes every agent (or notifies people).

Scope comes from the composer ("Who is @everyone for?"): people / agents /
both. The backend expands it: agents-scope with 2+ agents means TEAM MODE
(one swarm where the agents work together in turns), a single agent just
runs alone, and people-scope notifies all other conversation members and
never wakes agents.
"""
import asyncio
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.llm import FakeLLMClient, set_fake_llm_client
from app.models.agent import AgentRun
from app.models.communication import ConversationMember
from app.models.workspace import User, WorkspaceMember, WorkspaceRole

from tests.test_agents import make_agent, make_channel, make_workspace, result


@pytest.fixture(autouse=True)
def _clear_fake():
    # Drop the injected fake client after each test so it cannot leak into
    # other test modules and make an "unconfigured" test look configured.
    yield
    set_fake_llm_client(None)


async def _wait_runs(client, ws_id, count, timeout=15.0):
    deadline = asyncio.get_event_loop().time() + timeout
    last = []
    while asyncio.get_event_loop().time() < deadline:
        r = await client.get(f"/api/v1/workspaces/{ws_id}/agent-runs?limit=20")
        assert r.status_code == 200, r.text
        data = r.json()
        items = data.get("items") if isinstance(data, dict) else data
        last = [i for i in (items or []) if i["status"] in ("succeeded", "failed", "cancelled")]
        if len(last) >= count:
            return last[:count]
        await asyncio.sleep(0.1)
    raise AssertionError(f"expected {count} finished runs, got {last}")


@pytest.mark.asyncio
async def test_everyone_with_two_agents_starts_team_mode(client):
    """@everyone with 2+ agents is team mode: ONE swarm, agents in turns."""
    import json as _json

    ws = await make_workspace(client)
    a1 = await make_agent(client, ws["id"], name="Alpha", description="Outlines.")
    a2 = await make_agent(client, ws["id"], name="Beta", description="Writes.")
    channel = await make_channel(client, ws["id"])

    plan = _json.dumps(
        {
            "steps": [
                {"agent_slug": "alpha", "title": "Outline", "instructions": "Make the outline."},
                {"agent_slug": "beta", "title": "Write", "instructions": "Write it fully."},
            ]
        }
    )
    set_fake_llm_client(FakeLLMClient([result(plan), result("OUTLINE"), result("DRAFT"), result("FINAL")]))
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages",
        json={"body": "@everyone status update please", "everyone_scope": "both"},
    )
    assert r.status_code == 201, r.text

    deadline = asyncio.get_event_loop().time() + 15.0
    swarm = None
    while asyncio.get_event_loop().time() < deadline:
        listing = await client.get(f"/api/v1/workspaces/{ws['id']}/swarms")
        items = listing.json()
        if items and items[0]["status"] in ("succeeded", "failed"):
            swarm = items[0]
            break
        await asyncio.sleep(0.1)
    assert swarm is not None and swarm["status"] == "succeeded", swarm
    assert {t["agent_id"] for t in swarm["tasks"]} == {a1["id"], a2["id"]}
    assert all(t["status"] == "succeeded" for t in swarm["tasks"])

    # No separate per-agent direct runs: the team worked together instead.
    runs = await client.get(f"/api/v1/workspaces/{ws['id']}/agent-runs?limit=20")
    kinds = {i["kind"] for i in runs.json()}
    assert kinds == {"swarm_step", "swarm_synthesis"}

    # The message itself carries mentions for the other members (the author
    # is the only other member here but must be excluded).
    msgs = await client.get(f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages")
    mine = [m for m in msgs.json() if "@everyone" in (m.get("body") or "")]
    assert mine and str(mine[0]["author_id"]) not in (mine[0].get("mentions") or [])


@pytest.mark.asyncio
async def test_everyone_people_does_not_wake_agents(client):
    ws = await make_workspace(client)
    await make_agent(client, ws["id"], name="Alpha")
    channel = await make_channel(client, ws["id"])

    set_fake_llm_client(FakeLLMClient([result("should not run")]))
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages",
        json={"body": "@everyone heads up team", "everyone_scope": "people"},
    )
    assert r.status_code == 201, r.text

    await asyncio.sleep(1.5)  # routing is synchronous-ish; give it a moment
    runs = await client.get(f"/api/v1/workspaces/{ws['id']}/agent-runs?limit=20")
    data = runs.json()
    items = data.get("items") if isinstance(data, dict) else data
    assert items == []


@pytest.mark.asyncio
async def test_everyone_scope_missing_still_wakes_agents(client, db_engine):
    """Typed @everyone without a scope (e.g. API clients) behaves as agents."""
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="Alpha")
    channel = await make_channel(client, ws["id"])

    set_fake_llm_client(FakeLLMClient([result("Alpha here.")]))
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages",
        json={"body": "@everyone hi all"},
    )
    assert r.status_code == 201, r.text

    runs = await _wait_runs(client, ws["id"], 1)
    assert runs[0]["agent_id"] == agent["id"]


@pytest.mark.asyncio
async def test_invalid_everyone_scope_rejected(client):
    ws = await make_workspace(client)
    channel = await make_channel(client, ws["id"])
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages",
        json={"body": "@everyone hi", "everyone_scope": "bogus"},
    )
    assert r.status_code == 422, r.text


@pytest.mark.asyncio
async def test_everyone_open_excel_runs_one_agent_directly(client):
    """"@everyone open the excel" is one action, not teamwork: no swarm is
    planned, one agent runs directly and the file is attached to its reply."""
    ws = await make_workspace(client)
    await make_agent(client, ws["id"], name="Alpha")
    await make_agent(client, ws["id"], name="Beta")
    channel = await make_channel(client, ws["id"])

    set_fake_llm_client(FakeLLMClient([result("Here is your blank Excel sheet:")]))
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages",
        json={"body": "@everyone open the excel", "everyone_scope": "agents"},
    )
    assert r.status_code == 201, r.text

    runs = await _wait_runs(client, ws["id"], 1)
    assert [i["kind"] for i in runs] == ["direct"]
    swarms = await client.get(f"/api/v1/workspaces/{ws['id']}/swarms")
    assert swarms.json() == []

    # The answer (and its generated file) lives in the thread under the tag.
    msgs = (await client.get(f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages")).json()
    tagged = next(m for m in msgs if m["body"].startswith("@everyone"))
    thread = (await client.get(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages/{tagged['id']}/thread"
    )).json()
    files = [a for m in thread for a in (m.get("attachments") or [])]
    assert files and files[0]["kind"] == "xlsx", files


@pytest.mark.asyncio
async def test_team_reply_is_attributed_to_the_team(client):
    """The team's final answer is posted by the lead agent's user but carries
    the swarm run, so the UI shows Team instead of one member."""
    import json as _json

    ws = await make_workspace(client)
    await make_agent(client, ws["id"], name="Alpha", description="Outlines.")
    await make_agent(client, ws["id"], name="Beta", description="Writes.")
    channel = await make_channel(client, ws["id"])

    plan = _json.dumps({"steps": [
        {"agent_slug": "alpha", "title": "Outline", "instructions": "Make the outline."},
        {"agent_slug": "beta", "title": "Write", "instructions": "Write it fully."},
    ]})
    set_fake_llm_client(FakeLLMClient([result(plan), result("OUTLINE"), result("DRAFT"), result("I have completed the task.")]))
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages",
        json={"body": "@everyone write a summary", "everyone_scope": "both"},
    )
    assert r.status_code == 201, r.text

    deadline = asyncio.get_event_loop().time() + 15.0
    msg = None
    while asyncio.get_event_loop().time() < deadline:
        msgs = await client.get(f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages")
        my = [m for m in msgs.json() if "completed the task" in (m.get("body") or "")]
        if my:
            msg = my[0]
            break
        await asyncio.sleep(0.1)
    assert msg is not None, "team synthesis reply was not posted"
    assert msg["swarm_run_id"], msg
    # Step notes are not posted as chat messages at all.
    msgs = await client.get(f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages")
    bodies = [m.get("body") for m in msgs.json()]
    assert "OUTLINE" not in bodies and "DRAFT" not in bodies
