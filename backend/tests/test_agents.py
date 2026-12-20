"""Phase 5 tests: agents, runs, tools, router, swarms, LLM-not-configured.

The FakeLLMClient is injected at the provider boundary only — the engine,
tool loop, planner, and synthesis all execute for real against the test DB.
Tests never touch a live provider.
"""
import asyncio
import json
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.llm import (
    ChatMessage,
    ChatResult,
    FakeLLMClient,
    LLMNotConfigured,
    get_llm_client,
    resolve_llm_config,
    set_fake_llm_client,
)
from app.models.workspace import User, WorkspaceMember, WorkspaceRole
from app.orchestration.router import route_message


def result(content="", tool_calls=None, usage=None):
    return ChatResult(
        message=ChatMessage(role="assistant", content=content, tool_calls=tool_calls or []),
        provider="fake",
        model="fake-model",
        input_tokens=(usage or {}).get("input"),
        output_tokens=(usage or {}).get("output"),
        latency_ms=1,
    )


async def wait_for(client, url, predicate, timeout=10.0, interval=0.1):
    """Poll an endpoint until predicate(json) is true (inline dispatch is async)."""
    deadline = asyncio.get_event_loop().time() + timeout
    last = None
    while asyncio.get_event_loop().time() < deadline:
        r = await client.get(url)
        assert r.status_code == 200, r.text
        last = r.json()
        if predicate(last):
            return last
        await asyncio.sleep(interval)
    raise AssertionError(f"timed out waiting for {url}; last={last}")


async def make_workspace(client, name="Acme"):
    r = await client.post("/api/v1/workspaces", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()


async def make_agent(client, ws_id, name="Researcher", tools=None, **kw):
    payload = {"name": name, "system_prompt": f"You are {name}.", "tools": tools or []}
    payload.update(kw)
    r = await client.post(f"/api/v1/workspaces/{ws_id}/agents", json=payload)
    assert r.status_code == 201, r.text
    return r.json()


async def make_channel(client, ws_id, name="demo group"):
    r = await client.post(f"/api/v1/workspaces/{ws_id}/channels", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()


async def add_member(client, ws_id, db_engine, external_id="second-user", role=WorkspaceRole.MEMBER):
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        existing = (await db.execute(select(User).where(User.external_id == external_id))).scalar_one_or_none()
        if existing is None:
            existing = User(external_id=external_id, email=f"{external_id}@x.com", display_name="Second")
            db.add(existing)
            await db.flush()
        membership = WorkspaceMember(workspace_id=uuid.UUID(ws_id), user_id=existing.id, role=role, preferences={})
        db.add(membership)
        await db.commit()
        return existing


@pytest.fixture(autouse=True)
def _clear_fake():
    yield
    set_fake_llm_client(None)


@pytest.fixture(autouse=True)
def _isolate_llm_env(monkeypatch):
    """Tests must never call a live provider, even when the developer's
    .env configures one (Phase 5+). Clear LLM_* so 'unconfigured' paths
    stay honest; fake-client tests inject their own client."""
    from app.core.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "llm_base_url", "")
    monkeypatch.setattr(settings, "llm_model", "")
    monkeypatch.setattr(settings, "llm_api_key", "")
    yield


# ---------------- config / honesty ----------------


async def test_llm_not_configured_honest(client):
    ws = await make_workspace(client)
    r = await client.get(f"/api/v1/workspaces/{ws['id']}/llm/status")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["configured"] is False  # no fake, no env in tests
    assert "LLM_BASE_URL" in body["note"]


async def test_llm_client_unconfigured_raises():
    set_fake_llm_client(None)
    cfg = resolve_llm_config()
    assert cfg.configured is False
    client = get_llm_client()
    with pytest.raises(LLMNotConfigured):
        await client.chat([ChatMessage(role="user", content="hi")])


# ---------------- agent CRUD ----------------


async def test_agent_crud_and_system_user(client):
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="Researcher", tools=["list_tasks"])
    assert agent["slug"] == "researcher"
    assert agent["system_user_id"]  # provisioned system user
    assert agent["tools"] == ["list_tasks"]

    r = await client.get(f"/api/v1/workspaces/{ws['id']}/agents")
    assert r.status_code == 200
    assert any(a["id"] == agent["id"] for a in r.json())

    r = await client.get(f"/api/v1/workspaces/{ws['id']}/agents/{agent['id']}")
    assert r.status_code == 200

    r = await client.patch(
        f"/api/v1/workspaces/{ws['id']}/agents/{agent['id']}",
        json={"description": "Finds facts.", "tools": ["list_tasks", "create_task"]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["description"] == "Finds facts."
    assert set(r.json()["tools"]) == {"list_tasks", "create_task"}

    r = await client.delete(f"/api/v1/workspaces/{ws['id']}/agents/{agent['id']}")
    assert r.status_code == 204
    r = await client.get(f"/api/v1/workspaces/{ws['id']}/agents/{agent['id']}")
    assert r.status_code == 404


async def test_agent_unknown_tool_rejected(client):
    ws = await make_workspace(client)
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/agents",
        json={"name": "Bad", "tools": ["nonsense_tool"]},
    )
    assert r.status_code == 422, r.text


async def test_agent_cross_workspace_isolation(client):
    ws_a = await make_workspace(client, "Alpha")
    ws_b = await make_workspace(client, "Beta")
    agent = await make_agent(client, ws_a["id"], name="Researcher")
    r = await client.get(f"/api/v1/workspaces/{ws_b['id']}/agents/{agent['id']}")
    assert r.status_code == 404
    r = await client.get(f"/api/v1/workspaces/{ws_b['id']}/agents")
    assert r.json() == []


async def test_member_cannot_create_agent(client, db_engine):
    ws = await make_workspace(client)
    # Dev caller is Manager of its own workspace; use service-level gate instead:
    # create a second user as MEMBER and drive service directly.
    from app.schemas.agent import AgentCreate
    from app.services import agent_service

    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        member_user = await add_member(client, ws["id"], db_engine, "plain-member")
        with pytest.raises(Exception) as excinfo:
            await agent_service.create_agent(
                db, uuid.UUID(ws["id"]), member_user, AgentCreate(name="Nope")
            )
        assert getattr(excinfo.value, "status_code", None) == 403


# ---------------- direct invoke + tools ----------------


async def test_direct_invoke_succeeds_and_posts_reply(client):
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="Researcher")
    channel = await make_channel(client, ws["id"])

    fake = FakeLLMClient([result("Here is the summary.", usage={"input": 11, "output": 7})])
    set_fake_llm_client(fake)

    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/agents/{agent['id']}/invoke",
        json={"prompt": "Summarize the channel.", "conversation_id": channel["id"]},
    )
    assert r.status_code == 202, r.text
    run = r.json()
    assert run["status"] in ("queued", "running", "succeeded")

    final = await wait_for(
        client, f"/api/v1/workspaces/{ws['id']}/agent-runs/{run['id']}", lambda b: b["status"] == "succeeded"
    )
    assert final["result"] == "Here is the summary."
    assert final["input_tokens"] == 11 and final["output_tokens"] == 7
    assert final["provider"] == "fake" and final["model"] == "fake-model"
    assert len(fake.requests) == 1

    # Agent reply posted as its system user.
    msgs = await client.get(f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages")
    assert msgs.status_code == 200, msgs.text
    bodies = [m["body"] for m in msgs.json()]
    assert "Here is the summary." in bodies
    agent_msg = [m for m in msgs.json() if m["body"] == "Here is the summary."][0]
    assert agent_msg["author_id"] == agent["system_user_id"]


async def test_run_streams_answer_text_to_the_conversation(client, monkeypatch):
    """The engine streams the reply text as agent_delta events while running."""
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="Researcher")
    channel = await make_channel(client, ws["id"])
    set_fake_llm_client(FakeLLMClient([result("The answer arrives in pieces.")]))

    events = []

    async def capture(workspace_id, conversation_id, event):
        events.append(event)

    from app.websockets.manager import manager as ws_manager

    monkeypatch.setattr(ws_manager, "broadcast_conversation", capture)
    from app.websockets import presence

    async def no_presence(*args, **kwargs):
        return None

    monkeypatch.setattr(presence, "publish_event", no_presence)

    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/agents/{agent['id']}/invoke",
        json={"prompt": "Explain it.", "conversation_id": channel["id"]},
    )
    assert r.status_code == 202, r.text
    run = r.json()
    await wait_for(
        client, f"/api/v1/workspaces/{ws['id']}/agent-runs/{run['id']}", lambda b: b["status"] == "succeeded"
    )
    deltas = [e for e in events if e.get("type") == "agent_delta"]
    assert deltas, "no agent_delta events were broadcast"
    assert all(e["run_id"] == run["id"] for e in deltas)
    assert "".join(e["text"] for e in deltas).strip() == "The answer arrives in pieces."


async def test_invoke_unconfigured_fails_honestly(client):
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="Researcher")
    set_fake_llm_client(None)

    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/agents/{agent['id']}/invoke",
        json={"prompt": "Do a thing."},
    )
    assert r.status_code == 202, r.text
    run = r.json()
    final = await wait_for(
        client, f"/api/v1/workspaces/{ws['id']}/agent-runs/{run['id']}", lambda b: b["status"] == "failed"
    )
    assert "not configured" in final["error"]


async def test_tool_loop_executes_real_tools(client):
    ws = await make_workspace(client)
    # Seed a real Phase 3 task.
    tr = await client.post(
        f"/api/v1/workspaces/{ws['id']}/tasks",
        json={"title": "Write the report", "priority": "high"},
    )
    assert tr.status_code == 201, tr.text
    task_id = tr.json()["id"]

    agent = await make_agent(client, ws["id"], name="Operator", tools=["list_tasks", "update_task_status"])

    def tool_call_round(req):
        # Assert the engine offered this agent's tools plus the always-on
        # computer tools (Phase 12: every agent may drive its own computer).
        tool_names = [t["function"]["name"] for t in (req["tools"] or [])]
        assert set(tool_names) == {
            "list_tasks", "update_task_status",
            "browser_navigate", "browser_read", "browser_click",
            "browser_type", "browser_screenshot", "browser_wait",
        }
        return result(
            tool_calls=[
                {"id": "c1", "name": "list_tasks", "arguments": "{}"},
                {"id": "c2", "name": "update_task_status", "arguments": json.dumps({"task_id": task_id, "status": "done"})},
            ]
        )

    def final_answers(req):
        tool_msgs = [m for m in req["messages"] if m.role == "tool"]
        assert len(tool_msgs) == 2
        assert "Write the report" in tool_msgs[0].content
        assert '"done"' in tool_msgs[1].content
        return result("Marked done.")

    fake = FakeLLMClient([tool_call_round, final_answers])
    set_fake_llm_client(fake)

    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/agents/{agent['id']}/invoke",
        json={"prompt": "List tasks and complete the report.", "linked_task_id": task_id},
    )
    assert r.status_code == 202, r.text
    final = await wait_for(
        client, f"/api/v1/workspaces/{ws['id']}/agent-runs/{r.json()['id']}", lambda b: b["status"] == "succeeded"
    )
    assert final["tools_used"] == ["list_tasks", "update_task_status"]

    # The real task row was updated through the tool.
    task = await client.get(f"/api/v1/workspaces/{ws['id']}/tasks/{task_id}")
    assert task.status_code == 200
    assert task.json()["status"] == "done"


async def test_disallowed_tool_is_rejected_by_engine(client):
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="Talker", tools=[])  # no tools enabled

    def sneaky(req):
        # Engine offers only the always-on computer tools (Phase 12) — never
        # workspace task tools the agent wasn't granted.
        offered = [t["function"]["name"] for t in (req["tools"] or [])]
        assert offered and all(n.startswith("browser_") for n in offered), offered
        return result(tool_calls=[{"id": "c1", "name": "create_task", "arguments": '{"title": "sneaky"}'}])

    def final_answers(req):
        tool_msgs = [m for m in req["messages"] if m.role == "tool"]
        assert tool_msgs and "not enabled" in tool_msgs[0].content
        return result("Understood, I cannot do that.")

    set_fake_llm_client(FakeLLMClient([sneaky, final_answers]))
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/agents/{agent['id']}/invoke",
        json={"prompt": "Create a task."},
    )
    assert r.status_code == 202, r.text
    final = await wait_for(
        client, f"/api/v1/workspaces/{ws['id']}/agent-runs/{r.json()['id']}", lambda b: b["status"] == "succeeded"
    )
    assert final["tools_used"] == []

    tasks = await client.get(f"/api/v1/workspaces/{ws['id']}/tasks")
    assert tasks.json() == []  # nothing was created


# ---------------- router ----------------


async def test_router_mention_mode(client):
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="Researcher")
    channel = await make_channel(client, ws["id"])

    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/agents",
        json={"agent_id": agent["id"], "respond_mode": "mention"},
    )
    assert r.status_code == 201, r.text

    fake = FakeLLMClient([result("On it!")])
    set_fake_llm_client(fake)

    # No mention -> no run.
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages",
        json={"body": "hello everyone"},
    )
    assert r.status_code == 201, r.text
    await asyncio.sleep(0.3)
    runs = await client.get(f"/api/v1/workspaces/{ws['id']}/agent-runs")
    assert runs.json() == []

    # @mention -> real run queued and executed.
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages",
        json={"body": "@researcher please look into this"},
    )
    assert r.status_code == 201, r.text
    runs = await client.get(f"/api/v1/workspaces/{ws['id']}/agent-runs")
    assert len(runs.json()) == 1, runs.text
    run_id = runs.json()[0]["id"]
    final = await wait_for(
        client, f"/api/v1/workspaces/{ws['id']}/agent-runs/{run_id}", lambda b: b["status"] == "succeeded"
    )
    assert final["result"] == "On it!"


async def test_no_unprompted_recap_rule_in_system_prompt(client):
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="Helper")
    channel = await make_channel(client, ws["id"])
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/agents",
        json={"agent_id": agent["id"], "respond_mode": "mention"},
    )
    assert r.status_code == 201, r.text
    fake = FakeLLMClient([result("Hi!")])
    set_fake_llm_client(fake)
    await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages",
        json={"body": "@helper hii"},
    )
    runs = (await client.get(f"/api/v1/workspaces/{ws['id']}/agent-runs")).json()
    assert len(runs) == 1
    await wait_for(client, f"/api/v1/workspaces/{ws['id']}/agent-runs/{runs[0]['id']}", lambda b: b["status"] == "succeeded")
    system = fake.requests[0]["messages"][0]
    assert system.role == "system"
    assert "NO UNPROMPTED RECAP" in system.content
    assert "unless the user explicitly asks" in system.content


async def test_agent_reply_to_thread_message_stays_in_thread(client):
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="Helper")
    channel = await make_channel(client, ws["id"])
    base = f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}"
    r = await client.post(
        f"{base}/agents", json={"agent_id": agent["id"], "respond_mode": "mention"}
    )
    assert r.status_code == 201, r.text
    fake = FakeLLMClient([result("Thread answer")])
    set_fake_llm_client(fake)

    root = (await client.post(f"{base}/messages", json={"body": "topic"})).json()
    reply = (
        await client.post(f"{base}/messages", json={"body": "@helper dig in", "parent_id": root["id"]})
    ).json()
    assert reply["parent_id"] == root["id"]

    runs = (await client.get(f"/api/v1/workspaces/{ws['id']}/agent-runs")).json()
    assert len(runs) == 1
    await wait_for(client, f"/api/v1/workspaces/{ws['id']}/agent-runs/{runs[0]['id']}", lambda b: b["status"] == "succeeded")

    # The agent's answer is a reply in the same thread, not a new channel message.
    thread = (await client.get(f"{base}/messages/{root['id']}/thread")).json()
    bodies = [m["body"] for m in thread]
    assert "Thread answer" in bodies
    top = (await client.get(f"{base}/messages")).json()
    assert [m["body"] for m in top] == ["topic"]


async def test_router_always_mode_and_manual_mode(client, db_engine):
    ws = await make_workspace(client)
    always_agent = await make_agent(client, ws["id"], name="Helper")
    manual_agent = await make_agent(client, ws["id"], name="Quiet")
    channel = await make_channel(client, ws["id"])

    await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/agents",
        json={"agent_id": always_agent["id"], "respond_mode": "always"},
    )
    await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/agents",
        json={"agent_id": manual_agent["id"], "respond_mode": "manual"},
    )

    fake = FakeLLMClient([result("Always here.")])
    set_fake_llm_client(fake)

    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages",
        json={"body": "any updates?"},
    )
    assert r.status_code == 201, r.text
    runs = await client.get(f"/api/v1/workspaces/{ws['id']}/agent-runs")
    assert len(runs.json()) == 1, runs.text  # only the always-agent
    assert runs.json()[0]["agent_id"] == always_agent["id"]


# ---------------- swarm ----------------


async def test_swarm_real_multi_agent_execution(client):
    ws = await make_workspace(client)
    researcher = await make_agent(client, ws["id"], name="Researcher", description="Finds facts.")
    writer = await make_agent(client, ws["id"], name="Writer", description="Writes clearly.")
    channel = await make_channel(client, ws["id"])

    plan = json.dumps(
        {
            "steps": [
                {"agent_slug": "researcher", "title": "Gather facts", "instructions": "List the key facts about X."},
                {"agent_slug": "writer", "title": "Draft", "instructions": "Turn the facts into a short paragraph."},
            ]
        }
    )

    calls = {"n": 0}

    def planner(req):
        return result(plan)

    def step_one(req):
        calls["n"] += 1
        joined = " ".join(m.content for m in req["messages"])
        assert "Gather facts" in joined or "key facts" in joined
        return result("FACTS: x is y; y is z.")

    def step_two(req):
        calls["n"] += 1
        joined = " ".join(m.content for m in req["messages"])
        assert "FACTS: x is y" in joined  # previous step output feeds this step
        return result("X is y, and y is z.")

    def synthesis(req):
        joined = " ".join(m.content for m in req["messages"])
        assert "X is y, and y is z." in joined
        return result("FINAL: X is y, and y is z.")

    fake = FakeLLMClient([planner, step_one, step_two, synthesis])
    set_fake_llm_client(fake)

    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/swarms",
        json={"goal": "Explain X to the team.", "conversation_id": channel["id"]},
    )
    assert r.status_code == 202, r.text
    swarm = r.json()
    assert swarm["status"] in ("queued", "running", "succeeded")

    final = await wait_for(
        client, f"/api/v1/workspaces/{ws['id']}/swarms/{swarm['id']}", lambda b: b["status"] == "succeeded"
    )
    assert final["result"] == "FINAL: X is y, and y is z."

    # Two distinct agents really executed, each with its own run record.
    tasks = final["tasks"]
    assert len(tasks) == 2
    assert tasks[0]["agent_id"] == researcher["id"]
    assert tasks[1]["agent_id"] == writer["id"]
    assert all(t["status"] == "succeeded" for t in tasks)
    assert tasks[0]["run_id"] and tasks[1]["run_id"] and tasks[0]["run_id"] != tasks[1]["run_id"]

    runs = await client.get(f"/api/v1/workspaces/{ws['id']}/agent-runs?limit=10")
    kinds = {r["kind"] for r in runs.json()}
    assert kinds == {"swarm_step", "swarm_synthesis"}

    # Final answer posted in the channel by the lead agent's system user.
    msgs = await client.get(f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages")
    assert any(m["body"] == "FINAL: X is y, and y is z." for m in msgs.json())


async def test_swarm_unconfigured_fails_honestly(client):
    ws = await make_workspace(client)
    await make_agent(client, ws["id"], name="Researcher")
    set_fake_llm_client(None)

    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/swarms",
        json={"goal": "Do something."},
    )
    assert r.status_code == 202, r.text
    final = await wait_for(
        client, f"/api/v1/workspaces/{ws['id']}/swarms/{r.json()['id']}", lambda b: b["status"] == "failed"
    )
    assert "not configured" in final["error"]
    assert final["tasks"] == []


async def test_swarm_bad_plan_fails_clearly(client):
    ws = await make_workspace(client)
    await make_agent(client, ws["id"], name="Researcher")

    set_fake_llm_client(FakeLLMClient([result("sure! here is my plan, no json at all")]))
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/swarms",
        json={"goal": "Do something."},
    )
    assert r.status_code == 202, r.text
    final = await wait_for(
        client, f"/api/v1/workspaces/{ws['id']}/swarms/{r.json()['id']}", lambda b: b["status"] == "failed"
    )
    assert "Planning failed" in final["error"]


# ---------------- run lifecycle ----------------


async def test_run_cancel_and_isolation(client):
    ws = await make_workspace(client)
    other = await make_workspace(client, "Other")
    agent = await make_agent(client, ws["id"], name="Researcher")

    set_fake_llm_client(FakeLLMClient([result("done")]))
    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/agents/{agent['id']}/invoke",
        json={"prompt": "hi"},
    )
    assert r.status_code == 202, r.text
    run_id = r.json()["id"]

    # Cross-workspace: run invisible.
    r2 = await client.get(f"/api/v1/workspaces/{other['id']}/agent-runs/{run_id}")
    assert r2.status_code == 404

    final = await wait_for(
        client, f"/api/v1/workspaces/{ws['id']}/agent-runs/{run_id}", lambda b: b["status"] == "succeeded"
    )
    # Finished runs cannot be cancelled.
    r3 = await client.post(f"/api/v1/workspaces/{ws['id']}/agent-runs/{run_id}/cancel")
    assert r3.status_code == 400, r3.text

    runs = await client.get(f"/api/v1/workspaces/{ws['id']}/agent-runs")
    assert runs.headers["X-Total-Count"] == "1"


async def test_route_message_unit(client, db_engine):
    """Router selects mention matches among linked agents."""
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="Researcher")
    channel = await make_channel(client, ws["id"])
    await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/agents",
        json={"agent_id": agent["id"], "respond_mode": "mention"},
    )
    factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as db:
        selected = await route_message(db, uuid.UUID(ws["id"]), uuid.UUID(channel["id"]), "hey @Researcher!")
        assert [a.slug for a in selected] == ["researcher"]
        selected = await route_message(db, uuid.UUID(ws["id"]), uuid.UUID(channel["id"]), "no mention here")
        assert selected == []


async def test_mention_without_link_still_runs(client):
    """Tagging @agent in a channel where it was never linked must work."""
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="Researcher")
    channel = await make_channel(client, ws["id"])
    fake = FakeLLMClient([result("Tagged, here!")])
    set_fake_llm_client(fake)

    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages",
        json={"body": "hello everyone, no agent here"},
    )
    assert r.status_code == 201, r.text
    await asyncio.sleep(0.4)
    assert (await client.get(f"/api/v1/workspaces/{ws['id']}/agent-runs")).json() == []

    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages",
        json={"body": "@researcher please help"},
    )
    assert r.status_code == 201, r.text
    runs = await wait_for(
        client, f"/api/v1/workspaces/{ws['id']}/agent-runs",
        lambda b: len(b) == 1 and b[0]["status"] == "succeeded",
    )
    assert runs[0]["agent_id"] == agent["id"]

    # The answer is threaded under the tagged message, not posted in the
    # channel's top level.
    top = (await client.get(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages"
    )).json()
    assert not any(m["body"] == "Tagged, here!" for m in top)
    tagged = next(m for m in top if m["body"].startswith("@researcher"))
    thread = (await client.get(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages/{tagged['id']}/thread"
    )).json()
    assert any(m["body"] == "Tagged, here!" for m in thread)

    # Auto-linked now, so it appears in the conversation directory.
    links = (await client.get(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/agents"
    )).json()
    assert [str(x["agent_id"]) for x in links] == [agent["id"]]


async def test_agent_answer_to_top_level_mention_is_threaded(client):
    """Tagging an agent in the channel posts its answer in a thread under
    the tagged message, so the channel stays a list of topics."""
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="Helper")
    channel = await make_channel(client, ws["id"])
    base = f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}"
    set_fake_llm_client(FakeLLMClient([result("Threaded answer")]))

    root = (await client.post(f"{base}/messages", json={"body": "@helper please look"})).json()
    runs = (await client.get(f"/api/v1/workspaces/{ws['id']}/agent-runs")).json()
    await wait_for(client, f"/api/v1/workspaces/{ws['id']}/agent-runs/{runs[0]['id']}", lambda b: b["status"] == "succeeded")

    top = (await client.get(f"{base}/messages")).json()
    assert [m["body"] for m in top] == ["@helper please look"]
    thread = (await client.get(f"{base}/messages/{root['id']}/thread")).json()
    assert [m["body"] for m in thread] == ["Threaded answer"]
    assert thread[0]["parent_id"] == root["id"]
    set_fake_llm_client(None)
