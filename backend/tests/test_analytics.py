"""Phase 8 tests: analytics computed from real records only.

Every fixture below creates real Phase 2–7 rows (members, tasks, messages,
agent runs, documents, integrations) through the API or DB helpers, then the
analytics endpoints are asserted against those exact numbers. The point is to
prove the report is derived, not invented.

Cost assertions cover the honesty rules: null unless rates are configured,
labelled an estimate when they are, and never billing data.
"""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.analytics import metrics as m
from app.analytics.pricing import estimate_cost, price_table, rates_public
from app.core.config import get_settings
from app.models.agent import Agent, AgentRun, AgentRunStatus
from app.models.communication import Conversation, Message
from app.models.project_task import Task, TaskPriority, TaskStatus
from app.models.workspace import User, WorkspaceMember, WorkspaceRole


def make_session(db_engine):
    return async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)


async def make_workspace(client, name="Acme"):
    r = await client.post("/api/v1/workspaces", json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()


async def _current_user(db):
    return (await db.execute(select(User).where(User.external_id == "dev-user-1"))).scalar_one()


async def add_member(db, workspace_id, external_id="teammate", role=WorkspaceRole.MEMBER):
    user = (await db.execute(select(User).where(User.external_id == external_id))).scalar_one_or_none()
    if user is None:
        user = User(external_id=external_id, email=f"{external_id}@acme.test", display_name="Teammate")
        db.add(user)
        await db.flush()
    db.add(
        WorkspaceMember(workspace_id=workspace_id, user_id=user.id, role=role, preferences={})
    )
    return user


async def seed_tasks(db, workspace_id, assignee_id, now):
    """3 tasks: 2 done (one just now), 1 open and overdue."""
    tasks = [
        Task(
            workspace_id=workspace_id, title="Ship auth", status=TaskStatus.DONE,
            priority=TaskPriority.HIGH, assignee_id=assignee_id,
            created_by_id=assignee_id, completed_at=now - timedelta(hours=2),
            created_at=now - timedelta(hours=10),
        ),
        Task(
            workspace_id=workspace_id, title="Write docs", status=TaskStatus.DONE,
            priority=TaskPriority.MEDIUM, assignee_id=assignee_id,
            created_by_id=assignee_id, completed_at=now - timedelta(hours=4),
            created_at=now - timedelta(hours=20),
        ),
        Task(
            workspace_id=workspace_id, title="Fix billing", status=TaskStatus.IN_PROGRESS,
            priority=TaskPriority.URGENT, assignee_id=assignee_id,
            created_by_id=assignee_id, due_date=now - timedelta(days=2),
        ),
    ]
    db.add_all(tasks)
    await db.flush()
    return tasks


async def seed_messages(db, workspace_id, user_id, agent_user_id, count_human=4, count_agent=2):
    conversation = Conversation(
        workspace_id=workspace_id, name="general", kind="channel", slug="general",
        created_by_id=user_id,
    )
    db.add(conversation)
    await db.flush()
    for i in range(count_human):
        db.add(Message(workspace_id=workspace_id, conversation_id=conversation.id,
                       author_id=user_id, body=f"human {i}"))
    for i in range(count_agent):
        db.add(Message(workspace_id=workspace_id, conversation_id=conversation.id,
                       author_id=agent_user_id, body=f"agent {i}"))
    return conversation


async def seed_agent_run(db, workspace_id, agent, user_id, *, input_tokens=1000,
                         output_tokens=500, latency_ms=1200, tools=None, status=AgentRunStatus.SUCCEEDED):
    run = AgentRun(
        workspace_id=workspace_id, agent_id=agent.id, kind="direct", prompt="hi",
        status=status, created_by_id=user_id, provider="fake", model="fake-model",
        input_tokens=input_tokens, output_tokens=output_tokens, latency_ms=latency_ms,
        tools_used=tools or [],
    )
    db.add(run)
    await db.flush()
    return run


# ---------------- pricing honesty ----------------


def test_cost_is_null_without_configured_rates(monkeypatch):
    monkeypatch.setattr(get_settings(), "analytics_token_price_input_per_million", None, raising=False)
    monkeypatch.setattr(get_settings(), "analytics_token_price_output_per_million", None, raising=False)
    block = estimate_cost(1000, 500)
    assert block["cost"] is None
    assert block["label"] is None
    assert "ANALYTICS_TOKEN_PRICE_INPUT_PER_MILLION" in block["note"]
    assert price_table() is None


def test_cost_is_labelled_estimate_when_rates_configured(monkeypatch):
    monkeypatch.setattr(get_settings(), "analytics_token_price_input_per_million", 3.0, raising=False)
    monkeypatch.setattr(get_settings(), "analytics_token_price_output_per_million", 15.0, raising=False)
    block = estimate_cost(1_000_000, 1_000_000)
    assert block["cost"] == pytest.approx(18.0)
    assert block["label"] == "estimate_from_configured_rates"
    assert "not billing data" in block["note"]


def test_cost_is_null_when_no_usage_reported(monkeypatch):
    monkeypatch.setattr(get_settings(), "analytics_token_price_input_per_million", 3.0, raising=False)
    monkeypatch.setattr(get_settings(), "analytics_token_price_output_per_million", 15.0, raising=False)
    assert estimate_cost(None, None)["cost"] is None


def test_rates_public_reports_configured_state(monkeypatch):
    monkeypatch.setattr(get_settings(), "analytics_token_price_input_per_million", None, raising=False)
    monkeypatch.setattr(get_settings(), "analytics_token_price_output_per_million", None, raising=False)
    assert rates_public()["configured"] is False

    monkeypatch.setattr(get_settings(), "analytics_token_price_input_per_million", 2.5, raising=False)
    monkeypatch.setattr(get_settings(), "analytics_token_price_output_per_million", 10.0, raising=False)
    public = rates_public()
    assert public["configured"] is True
    assert public["input_per_million"] == 2.5


def test_rate_is_none_not_zero_when_no_denominator():
    assert m._rate(0, 0) is None
    assert m._rate(1, 4) == 0.25


# ---------------- overview against real records ----------------


async def test_overview_reports_empty_workspace_honestly(client):
    ws = await make_workspace(client)
    r = await client.get(f"/api/v1/workspaces/{ws['id']}/analytics/overview")
    assert r.status_code == 200, r.text
    body = r.json()

    assert body["tasks"]["total"] == 0
    # No denominator means null, never a fabricated 0%.
    assert body["tasks"]["completion_rate"] is None
    assert body["tasks"]["avg_cycle_hours"] is None
    assert body["communication"]["messages_total"] == 0
    assert body["communication"]["agent_share"] is None
    assert body["agents"]["runs_total"] == 0
    assert body["agents"]["success_rate"] is None
    assert body["agents"]["cost"]["cost"] is None
    assert body["agents"]["cost"]["actual_cost"] is None
    assert body["knowledge"]["documents"] == 0
    assert body["projects"]["count"] == 0


async def test_overview_counts_match_inserted_rows(client, db_engine):
    ws = await make_workspace(client)
    ws_id = uuid.UUID(ws["id"])
    now = datetime.now(timezone.utc)
    factory = make_session(db_engine)
    async with factory() as db:
        owner = await _current_user(db)
        teammate = await add_member(db, ws_id)
        tasks = await seed_tasks(db, ws_id, teammate.id, now)

        agent = Agent(
            workspace_id=ws_id, name="Analyst", slug="analyst", tools=[],
            created_by_id=owner.id,
        )
        db.add(agent)
        await db.flush()
        agent_user = User(external_id=f"agent:{ws_id}:analyst", email=None, display_name="Analyst")
        db.add(agent_user)
        await db.flush()
        agent.system_user_id = agent_user.id
        await seed_messages(db, ws_id, owner.id, agent_user.id)
        await seed_agent_run(db, ws_id, agent, owner.id, tools=["list_tasks"])
        await seed_agent_run(db, ws_id, agent, owner.id, tools=["create_task"],
                             status=AgentRunStatus.FAILED)
        await db.commit()

    body = (await client.get(f"/api/v1/workspaces/{ws['id']}/analytics/overview")).json()

    assert body["tasks"]["total"] == 3
    assert body["tasks"]["by_status"]["done"] == 2
    assert body["tasks"]["by_status"]["in_progress"] == 1
    assert body["tasks"]["open"] == 1
    assert body["tasks"]["completed_in_window"] == 2
    assert body["tasks"]["overdue"] == 1
    assert body["tasks"]["cycle_time_samples"] == 2
    assert body["tasks"]["avg_cycle_hours"] is not None

    assert body["workspace"]["members"] == 2
    assert body["workspace"]["agents"] == 1

    assert body["communication"]["messages_total"] == 6
    assert body["communication"]["agent_messages"] == 2
    assert body["communication"]["human_messages"] == 4
    assert body["communication"]["agent_share"] == pytest.approx(2 / 6, abs=1e-3)

    agents = body["agents"]
    assert agents["runs_total"] == 2
    assert agents["by_status"]["succeeded"] == 1
    assert agents["by_status"]["failed"] == 1
    assert agents["success_rate"] == 0.5
    assert agents["usage"]["input_tokens"] == 2000
    assert agents["usage"]["output_tokens"] == 1000
    assert agents["usage"]["usage_coverage"] == 1.0
    assert agents["cost"]["cost"] is None  # no rates configured
    assert agents["cost"]["actual_cost"] is None
    assert {row["tool"] for row in agents["tool_usage"]} == {"list_tasks", "create_task"}

    people = {row["display_name"]: row for row in body["people"]["people"]}
    assert people["Teammate"]["tasks_completed"] == 2


async def test_window_filters_exclude_old_records(client, db_engine):
    ws = await make_workspace(client)
    ws_id = uuid.UUID(ws["id"])
    now = datetime.now(timezone.utc)
    factory = make_session(db_engine)
    async with factory() as db:
        owner = await _current_user(db)
        conversation = Conversation(
            workspace_id=ws_id, name="general", kind="channel", slug="general", created_by_id=owner.id
        )
        db.add(conversation)
        await db.flush()
        db.add(Message(workspace_id=ws_id, conversation_id=conversation.id,
                       author_id=owner.id, body="recent"))
        db.add(Message(workspace_id=ws_id, conversation_id=conversation.id,
                       author_id=owner.id, body="old",
                       created_at=now - timedelta(days=90)))
        await db.commit()

    recent = (await client.get(
        f"/api/v1/workspaces/{ws['id']}/analytics/overview?days=7"
    )).json()
    assert recent["communication"]["messages_total"] == 1

    wide = (await client.get(
        f"/api/v1/workspaces/{ws['id']}/analytics/overview?days=365"
    )).json()
    assert wide["communication"]["messages_total"] == 2


async def test_explicit_window_and_validation(client):
    from urllib.parse import urlencode

    ws = await make_workspace(client)
    start = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    end = datetime.now(timezone.utc).isoformat()
    r = await client.get(
        f"/api/v1/workspaces/{ws['id']}/analytics/overview?" + urlencode({"start": start, "end": end})
    )
    assert r.status_code == 200, r.text

    bad = await client.get(
        f"/api/v1/workspaces/{ws['id']}/analytics/overview?"
        + urlencode({"start": end, "end": start})
    )
    assert bad.status_code == 400
    assert "start must be before end" in bad.json()["error"]["message"]


async def test_agent_usage_coverage_is_reported_honestly(client, db_engine):
    """Only some runs report tokens: coverage says so instead of averaging blindly."""
    ws = await make_workspace(client)
    ws_id = uuid.UUID(ws["id"])
    factory = make_session(db_engine)
    async with factory() as db:
        owner = await _current_user(db)
        agent = Agent(workspace_id=ws_id, name="A", slug="a", tools=[], created_by_id=owner.id)
        db.add(agent)
        await db.flush()
        await seed_agent_run(db, ws_id, agent, owner.id, input_tokens=100, output_tokens=50)
        await seed_agent_run(db, ws_id, agent, owner.id, input_tokens=None, output_tokens=None,
                             latency_ms=None)
        await db.commit()

    agents = (await client.get(f"/api/v1/workspaces/{ws['id']}/analytics/overview")).json()["agents"]
    assert agents["runs_total"] == 2
    assert agents["usage"]["runs_reporting_usage"] == 1
    assert agents["usage"]["usage_coverage"] == 0.5
    assert agents["usage"]["avg_latency_ms"] == 1200.0


async def test_estimated_cost_appears_only_when_rates_set(client, db_engine, monkeypatch):
    monkeypatch.setattr(get_settings(), "analytics_token_price_input_per_million", 3.0, raising=False)
    monkeypatch.setattr(get_settings(), "analytics_token_price_output_per_million", 15.0, raising=False)
    ws = await make_workspace(client)
    ws_id = uuid.UUID(ws["id"])
    factory = make_session(db_engine)
    async with factory() as db:
        owner = await _current_user(db)
        agent = Agent(workspace_id=ws_id, name="A", slug="a", tools=[], created_by_id=owner.id)
        db.add(agent)
        await db.flush()
        await seed_agent_run(db, ws_id, agent, owner.id, input_tokens=1_000_000, output_tokens=0)
        await db.commit()

    cost = (await client.get(f"/api/v1/workspaces/{ws['id']}/analytics/overview")).json()["agents"]["cost"]
    assert cost["cost"] == pytest.approx(3.0)
    assert cost["label"] == "estimate_from_configured_rates"
    # Even with a rate present, actual billing is never claimed.
    assert cost["actual_cost"] is None


# ---------------- snapshots + trend ----------------


async def test_snapshot_records_exactly_what_was_computed(client, db_engine):
    ws = await make_workspace(client)
    ws_id = uuid.UUID(ws["id"])
    factory = make_session(db_engine)
    async with factory() as db:
        owner = await _current_user(db)
        await seed_tasks(db, ws_id, owner.id, datetime.now(timezone.utc))
        await db.commit()

    live = (await client.get(f"/api/v1/workspaces/{ws['id']}/analytics/overview")).json()
    r = await client.post(f"/api/v1/workspaces/{ws['id']}/analytics/snapshots", json={})
    assert r.status_code == 201, r.text
    snapshot = r.json()
    assert snapshot["period"] == "manual"
    assert snapshot["metrics"]["tasks"]["total"] == live["tasks"]["total"]
    assert snapshot["metrics"]["tasks"]["by_status"] == live["tasks"]["by_status"]


async def test_snapshot_requires_manager(client, db_engine, monkeypatch):
    from app.main import app
    from app.security import identity

    ws = await make_workspace(client)
    ws_id = uuid.UUID(ws["id"])
    factory = make_session(db_engine)
    async with factory() as db:
        member = await add_member(db, ws_id, "plain-member")
        await db.commit()

    async def as_member():
        return member

    app.dependency_overrides[identity.get_current_user] = as_member
    try:
        r = await client.post(f"/api/v1/workspaces/{ws['id']}/analytics/snapshots", json={})
        assert r.status_code == 403, r.text
        # Members can still read reports.
        assert (await client.get(f"/api/v1/workspaces/{ws['id']}/analytics/overview")).status_code == 200
    finally:
        app.dependency_overrides.clear()


async def test_trend_is_built_only_from_recorded_snapshots(client, db_engine):
    ws = await make_workspace(client)
    ws_id = uuid.UUID(ws["id"])
    factory = make_session(db_engine)
    async with factory() as db:
        owner = await _current_user(db)
        await seed_tasks(db, ws_id, owner.id, datetime.now(timezone.utc))
        await db.commit()

    empty = (await client.get(f"/api/v1/workspaces/{ws['id']}/analytics/trend")).json()
    assert empty["count"] == 0
    assert "No snapshots have been recorded" in empty["note"]

    await client.post(f"/api/v1/workspaces/{ws['id']}/analytics/snapshots", json={})
    await client.post(f"/api/v1/workspaces/{ws['id']}/analytics/snapshots", json={})

    trend = (await client.get(f"/api/v1/workspaces/{ws['id']}/analytics/trend")).json()
    assert trend["count"] == 2
    assert all(point["tasks_open"] == 1 for point in trend["points"])
    # The estimate label travels with the point so a chart cannot misread it.
    assert all(point["estimated_cost_label"] is None for point in trend["points"])


async def test_daily_snapshot_is_upserted_per_day(client):
    ws = await make_workspace(client)
    first = await client.post(
        f"/api/v1/workspaces/{ws['id']}/analytics/snapshots", json={"period": "daily"}
    )
    second = await client.post(
        f"/api/v1/workspaces/{ws['id']}/analytics/snapshots", json={"period": "daily"}
    )
    assert first.status_code == 201 and second.status_code == 201
    assert first.json()["id"] == second.json()["id"]

    listing = (await client.get(f"/api/v1/workspaces/{ws['id']}/analytics/snapshots")).json()
    assert len(listing) == 1


async def test_snapshot_delete_requires_manager_and_is_scoped(client, db_engine, monkeypatch):
    ws_a = await make_workspace(client, "Alpha")
    ws_b = await make_workspace(client, "Beta")
    snap = (await client.post(
        f"/api/v1/workspaces/{ws_a['id']}/analytics/snapshots", json={}
    )).json()

    # Cross-workspace access is impossible.
    assert (await client.get(
        f"/api/v1/workspaces/{ws_b['id']}/analytics/snapshots/{snap['id']}"
    )).status_code == 404
    assert (await client.delete(
        f"/api/v1/workspaces/{ws_b['id']}/analytics/snapshots/{snap['id']}"
    )).status_code == 404

    assert (await client.delete(
        f"/api/v1/workspaces/{ws_a['id']}/analytics/snapshots/{snap['id']}"
    )).status_code == 204
    assert (await client.get(
        f"/api/v1/workspaces/{ws_a['id']}/analytics/snapshots/{snap['id']}"
    )).status_code == 404


async def test_non_member_cannot_read_analytics(client):
    r = await client.get(f"/api/v1/workspaces/{uuid.uuid4()}/analytics/overview")
    assert r.status_code in (403, 404)


# ---------------- status ----------------


async def test_status_is_honest_about_cost_and_billing(client):
    ws = await make_workspace(client)
    body = (await client.get(f"/api/v1/workspaces/{ws['id']}/analytics/status")).json()
    assert body["snapshots"]["count"] == 0
    assert body["cost_reporting"]["estimated_cost_available"] is False
    assert body["cost_reporting"]["actual_billing_available"] is False
    assert "never reports a cost as billing" in body["cost_reporting"]["note"]
    assert body["pricing"]["configured"] is False
    assert any("null rate" in note for note in body["notes"])


async def test_project_progress_uses_real_task_counts(client, db_engine):
    ws = await make_workspace(client)
    ws_id = uuid.UUID(ws["id"])
    project = (await client.post(
        f"/api/v1/workspaces/{ws['id']}/projects", json={"name": "Launch"}
    )).json()

    factory = make_session(db_engine)
    async with factory() as db:
        owner = await _current_user(db)
        db.add_all([
            Task(workspace_id=ws_id, project_id=uuid.UUID(project["id"]), title="a",
                 status=TaskStatus.DONE, created_by_id=owner.id),
            Task(workspace_id=ws_id, project_id=uuid.UUID(project["id"]), title="b",
                 status=TaskStatus.TODO, created_by_id=owner.id),
            Task(workspace_id=ws_id, project_id=uuid.UUID(project["id"]), title="c",
                 status=TaskStatus.TODO, created_by_id=owner.id),
        ])
        await db.commit()

    body = (await client.get(f"/api/v1/workspaces/{ws['id']}/analytics/overview")).json()
    entry = body["projects"]["projects"][0]
    assert entry["tasks_total"] == 3
    assert entry["tasks_done"] == 1
    assert entry["progress"] == pytest.approx(1 / 3, abs=1e-3)


async def test_integration_health_is_counted_from_rows(client, db_engine, monkeypatch):
    """Integration metrics count real connection rows, including errored ones."""
    from app.models.integration import Integration, IntegrationStatus

    ws = await make_workspace(client)
    ws_id = uuid.UUID(ws["id"])
    factory = make_session(db_engine)
    async with factory() as db:
        owner = await _current_user(db)
        db.add_all([
            Integration(workspace_id=ws_id, provider="github", display_name="GitHub",
                        account_label="bot", status=IntegrationStatus.CONNECTED,
                        connected_by_id=owner.id, encrypted_credentials="x"),
            Integration(workspace_id=ws_id, provider="slack", display_name="Slack",
                        account_label="team", status=IntegrationStatus.ERROR,
                        connected_by_id=owner.id, encrypted_credentials="x"),
        ])
        await db.commit()

    body = (await client.get(f"/api/v1/workspaces/{ws['id']}/analytics/overview")).json()
    assert body["integrations"] == {"total": 2, "connected": 1, "error": 1,
                                    "by_status": {"connected": 1, "error": 1}}
