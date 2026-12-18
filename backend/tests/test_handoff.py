"""Handoff: one agent really transfers work to another agent.

The first agent calls the handoff tool with a summary; the engine then starts
a real run for the target agent (its own model/prompt/tools), which finishes
the job. The FakeLLMClient is injected at the provider boundary only.
"""
import asyncio

import pytest

from app.agents.llm import FakeLLMClient, set_fake_llm_client
from app.models.agent import AgentRun

from tests.test_agents import make_agent, make_channel, make_workspace, result


@pytest.fixture(autouse=True)
def _clear_fake():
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
            return last
        await asyncio.sleep(0.1)
    raise AssertionError(f"expected {count} finished runs, got {last}")


@pytest.mark.asyncio
async def test_agent_hands_off_to_another_agent(client, db_engine):
    ws = await make_workspace(client)
    planner = await make_agent(client, ws["id"], name="Planner", description="Plans the work.")
    writer = await make_agent(client, ws["id"], name="Writer", description="Writes the final text.")
    channel = await make_channel(client, ws["id"])

    handoff_call = [{
        "id": "call_1",
        "name": "handoff",
        "arguments": '{"agent": "writer", "reason": "Writing is their job", '
                    '"summary": "Outline is ready: intro, body, conclusion. Write it."}',
    }]
    set_fake_llm_client(FakeLLMClient([
        result("Handing this to Writer.", tool_calls=handoff_call),
        result("Outline is ready."),
        result("Final text written by Writer."),
    ]))

    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages",
        json={"body": "@planner write the report"},
    )
    assert r.status_code == 201, r.text

    runs = await _wait_runs(client, ws["id"], 2)
    by_agent = {run["agent_id"]: run for run in runs}
    assert planner["id"] in by_agent and writer["id"] in by_agent, runs
    handoff_run = by_agent[writer["id"]]
    assert handoff_run["kind"] == "handoff"
    assert handoff_run["status"] == "succeeded", handoff_run
    assert "Outline is ready" in handoff_run["prompt"]
    assert "Writing is their job" in handoff_run["prompt"]

    # The source run keeps the transfer record the handoff card is drawn
    # from: who took over, why, and the target run.
    source = by_agent[planner["id"]]
    assert source["handoff"], source
    assert source["handoff"]["to_agent_id"] == writer["id"]
    assert source["handoff"]["to_agent_name"] == "Writer"
    assert source["handoff"]["reason"] == "Writing is their job"
    assert source["handoff"]["to_run_id"] == handoff_run["id"]
    assert "Outline is ready" in source["handoff"]["summary"]

    # The target agent's reply is posted in the conversation.
    msgs = await client.get(f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages")
    bodies = [m["body"] for m in msgs.json()]
    assert any("Final text written by Writer." in b for b in bodies), bodies


@pytest.mark.asyncio
async def test_handoff_rejects_unknown_target(client, db_engine):
    ws = await make_workspace(client)
    solo = await make_agent(client, ws["id"], name="Solo")
    channel = await make_channel(client, ws["id"])

    bad_call = [{"id": "call_1", "name": "handoff",
                 "arguments": '{"agent": "nobody", "summary": "x"}'}]
    set_fake_llm_client(FakeLLMClient([
        result("Trying.", tool_calls=bad_call),
        result("Nobody exists, so I finished it myself."),
    ]))

    r = await client.post(
        f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages",
        json={"body": "@solo do it"},
    )
    assert r.status_code == 201, r.text

    runs = await _wait_runs(client, ws["id"], 1)
    assert len([run for run in runs if run["kind"] == "handoff"]) == 0
    assert runs[0]["agent_id"] == solo["id"]
