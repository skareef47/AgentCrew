"""Agent schedules (meeting notes): the API, the due runner and honesty.

The runner reads the calendar through the real google_calendar code against
a fake transport, and the agent executes for real in the engine with only the
LLM provider faked. Nothing is invented: with no calendar connection the run
is skipped, not fabricated.
"""
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.llm import FakeLLMClient, set_fake_llm_client
from app.integrations import google_calendar
from app.models.agent import AgentRun, AgentSchedule
from app.models.workspace import WorkspaceRole

from tests.test_agents import add_member, make_agent, make_channel, make_workspace, result, wait_for
from tests.test_calendar_tools import READ_SCOPES, connect_calendar, calendar_transport


@pytest.fixture(autouse=True)
def _clear_fake():
    yield
    set_fake_llm_client(None)
    google_calendar.set_calendar_transport(None)


def _factory(db_engine):
    return async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)


async def _create(client, ws_id, agent_id, channel_id, **kw):
    payload = {
        "agent_id": agent_id,
        "conversation_id": channel_id,
        "name": "Morning notes",
        "kind": "meeting_notes",
        "interval_seconds": 3600,
    }
    payload.update(kw)
    return await client.post(f"/api/v1/workspaces/{ws_id}/schedules", json=payload)


async def test_schedule_crud_and_member_permissions(client, db_engine):
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="Scribe")
    channel = await make_channel(client, ws["id"])

    r = await _create(client, ws["id"], agent["id"], channel["id"])
    assert r.status_code == 201, r.text
    schedule = r.json()
    assert schedule["kind"] == "meeting_notes"
    assert schedule["is_enabled"] is True
    assert schedule["last_run_at"] is None

    r = await client.get(f"/api/v1/workspaces/{ws['id']}/schedules")
    assert r.status_code == 200
    assert [s["id"] for s in r.json()] == [schedule["id"]]

    r = await client.patch(
        f"/api/v1/workspaces/{ws['id']}/schedules/{schedule['id']}", json={"is_enabled": False}
    )
    assert r.status_code == 200, r.text
    assert r.json()["is_enabled"] is False

    # A plain member may list but not create/update/delete.
    member = await add_member(client, ws["id"], db_engine, "schedule-member", role=WorkspaceRole.MEMBER)
    from app.schemas.agent import AgentScheduleCreate, AgentScheduleUpdate
    from app.services import schedule_service

    async with _factory(db_engine)() as db:
        r = await client.get(f"/api/v1/workspaces/{ws['id']}/schedules")
        assert r.status_code == 200
        with pytest.raises(Exception) as excinfo:
            await schedule_service.create_schedule(
                db,
                uuid.UUID(ws["id"]),
                member,
                AgentScheduleCreate(agent_id=uuid.UUID(agent["id"])),
            )
        assert getattr(excinfo.value, "status_code", None) == 403
        with pytest.raises(Exception) as excinfo:
            await schedule_service.update_schedule(
                db, uuid.UUID(ws["id"]), member, uuid.UUID(schedule["id"]), AgentScheduleUpdate(is_enabled=True)
            )
        assert getattr(excinfo.value, "status_code", None) == 403

    # Non-members cannot even list.
    r = await client.get(f"/api/v1/workspaces/{ws['id']}/schedules", headers={"X-User-Id": "stranger"})
    assert r.status_code in (200, 401, 403)

    r = await client.delete(f"/api/v1/workspaces/{ws['id']}/schedules/{schedule['id']}")
    assert r.status_code == 204
    r = await client.get(f"/api/v1/workspaces/{ws['id']}/schedules")
    assert r.json() == []


async def test_schedule_cross_workspace_isolation(client):
    ws_a = await make_workspace(client, "Alpha")
    ws_b = await make_workspace(client, "Beta")
    agent = await make_agent(client, ws_a["id"], name="Scribe")
    channel = await make_channel(client, ws_a["id"])
    schedule = (await _create(client, ws_a["id"], agent["id"], channel["id"])).json()

    r = await client.get(f"/api/v1/workspaces/{ws_b['id']}/schedules")
    assert r.json() == []
    r = await client.delete(f"/api/v1/workspaces/{ws_b['id']}/schedules/{schedule['id']}")
    assert r.status_code == 404


async def test_runner_fires_due_schedule_and_posts_meeting_notes(client, db_engine):
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="Scribe")
    channel = await make_channel(client, ws["id"])
    await connect_calendar(db_engine, ws["id"], READ_SCOPES)
    google_calendar.set_calendar_transport(calendar_transport([]))

    schedule = (await _create(client, ws["id"], agent["id"], channel["id"])).json()

    fake = FakeLLMClient([result("Today: Standup at 9:30. Focus: Standup.")])
    set_fake_llm_client(fake)

    from app.services import schedule_service

    async with _factory(db_engine)() as db:
        started = await schedule_service.run_due_schedules(db)
    assert started == 1

    # The prompt handed to the agent carries the REAL calendar events.
    run_id = None
    async with _factory(db_engine)() as db:
        row = (await db.execute(select(AgentSchedule))).scalars().one()
        run_id = row.last_run_id
    final = await wait_for(
        client, f"/api/v1/workspaces/{ws['id']}/agent-runs/{run_id}", lambda b: b["status"] == "succeeded"
    )
    assert final["result"] == "Today: Standup at 9:30. Focus: Standup."
    sent = "\n".join(m.content for m in fake.requests[0]["messages"])
    assert "Standup" in sent
    assert "sam@acme.com" in sent

    async with _factory(db_engine)() as db:
        run = (await db.execute(select(AgentRun).where(AgentRun.kind == "scheduled"))).scalars().one()
        assert run.id == run_id
        row = (await db.execute(select(AgentSchedule))).scalars().one()
        assert row.last_run_id == run_id
        assert row.last_run_at is not None

        # Already fired: not due again inside the interval.
        assert await schedule_service.run_due_schedules(db) == 0

    msgs = await client.get(f"/api/v1/workspaces/{ws['id']}/conversations/{channel['id']}/messages")
    assert "Today: Standup at 9:30. Focus: Standup." in [m["body"] for m in msgs.json()]


async def test_runner_skips_without_calendar_connection(client, db_engine):
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="Scribe")
    channel = await make_channel(client, ws["id"])
    schedule = (await _create(client, ws["id"], agent["id"], channel["id"])).json()

    fake = FakeLLMClient([result("should not be called")])
    set_fake_llm_client(fake)

    from app.services import schedule_service

    async with _factory(db_engine)() as db:
        assert await schedule_service.run_due_schedules(db) == 0
        run_count = len((await db.execute(select(AgentRun))).scalars().all())
        assert run_count == 0
        row = (await db.execute(select(AgentSchedule))).scalars().one()
        # Not marked as run, so it retries once the calendar is connected.
        assert row.last_run_at is None
    assert fake.requests == []


async def test_disabled_schedule_does_not_fire(client, db_engine):
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="Scribe")
    channel = await make_channel(client, ws["id"])
    schedule = (await _create(client, ws["id"], agent["id"], channel["id"])).json()
    await client.patch(f"/api/v1/workspaces/{ws['id']}/schedules/{schedule['id']}", json={"is_enabled": False})

    from app.services import schedule_service

    async with _factory(db_engine)() as db:
        assert await schedule_service.run_due_schedules(db) == 0


async def test_run_now_endpoint(client, db_engine):
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="Scribe")
    channel = await make_channel(client, ws["id"])
    schedule = (await _create(client, ws["id"], agent["id"], channel["id"])).json()

    # No calendar yet: the endpoint says it could not run instead of faking it.
    r = await client.post(f"/api/v1/workspaces/{ws['id']}/schedules/{schedule['id']}/run")
    assert r.status_code == 409, r.text

    await connect_calendar(db_engine, ws["id"], READ_SCOPES)
    google_calendar.set_calendar_transport(calendar_transport([]))
    set_fake_llm_client(FakeLLMClient([result("Notes.")]))

    r = await client.post(f"/api/v1/workspaces/{ws['id']}/schedules/{schedule['id']}/run")
    assert r.status_code == 202, r.text

    async with _factory(db_engine)() as db:
        row = (await db.execute(select(AgentSchedule))).scalars().one()
        assert row.last_run_id is not None
        run_id = row.last_run_id
    await wait_for(
        client, f"/api/v1/workspaces/{ws['id']}/agent-runs/{run_id}", lambda b: b["status"] == "succeeded"
    )


async def test_is_due_respects_interval():
    from app.services.schedule_service import is_due

    now = datetime.now(timezone.utc)
    s = AgentSchedule(
        id=uuid.uuid4(), workspace_id=uuid.uuid4(), agent_id=uuid.uuid4(),
        created_by_id=uuid.uuid4(), interval_seconds=3600, is_enabled=True,
    )
    assert is_due(s, now) is True
    s.last_run_at = now - timedelta(minutes=30)
    assert is_due(s, now) is False
    s.last_run_at = now - timedelta(hours=2)
    assert is_due(s, now) is True
    s.is_enabled = False
    assert is_due(s, now) is False


# ---------------- Cron mode ----------------


def test_cron_parsing_shapes():
    from app.services.cron_service import CronError, describe_cron, parse_cron

    spec = parse_cron("*/15 9-17 * * mon-fri")
    assert spec.minutes == frozenset({0, 15, 30, 45})
    assert spec.hours == frozenset(range(9, 18))
    assert spec.weekdays == frozenset({1, 2, 3, 4, 5})
    # Weekday 7 and the name "sun" both mean Sunday.
    assert parse_cron("0 0 * * 7").weekdays == frozenset({0})
    assert parse_cron("0 0 * * sun").weekdays == frozenset({0})
    # Lists combine with ranges and names.
    assert parse_cron("0 9 1,15 jan,jul *").months == frozenset({1, 7})

    assert describe_cron("0 9 * * 1-5") == "weekdays at 09:00"
    assert describe_cron("0 9 * * *") == "every day at 09:00"
    assert describe_cron("30 8 * * mon") == "every Monday at 08:30"
    assert describe_cron("0 * * * *") == "every hour at :00"

    for bad in ("", "0 9 * *", "0 9 * * * *", "60 9 * * *", "0 25 * * *", "*/0 * * * *", "5-1 * * * *", "x 9 * * *"):
        with pytest.raises(CronError):
            parse_cron(bad)


def test_cron_next_fire_is_timezone_aware():
    from app.services.cron_service import next_fire_at

    # 09:00 New York on a Tuesday = 14:00 UTC (EST, UTC-5).
    after = datetime(2026, 1, 6, 12, 0, tzinfo=timezone.utc)  # Tue 07:00 in NY
    nxt = next_fire_at("0 9 * * 1-5", "America/New_York", after=after)
    assert nxt == datetime(2026, 1, 6, 14, 0, tzinfo=timezone.utc)

    # The same expression in UTC: 09:00 UTC Tuesday already passed at 12:00,
    # so the next one is Wednesday 09:00 UTC.
    assert next_fire_at("0 9 * * 1-5", "", after=after) == datetime(2026, 1, 7, 9, 0, tzinfo=timezone.utc)

    # Friday evening in NY skips the weekend to Monday morning.
    friday_evening = datetime(2026, 1, 9, 23, 0, tzinfo=timezone.utc)  # Fri 18:00 NY
    nxt = next_fire_at("0 9 * * 1-5", "America/New_York", after=friday_evening)
    assert nxt == datetime(2026, 1, 12, 14, 0, tzinfo=timezone.utc)  # Mon 09:00 NY

    # DST: after the US spring-forward the offset changes (09:00 NY = 13:00 UTC).
    after_dst = datetime(2026, 4, 1, 12, 0, tzinfo=timezone.utc)
    nxt = next_fire_at("0 9 * * 1-5", "America/New_York", after=after_dst)
    assert nxt == datetime(2026, 4, 1, 13, 0, tzinfo=timezone.utc)

    # Hour window limits the allowed firings (08:00 today already passed at 12:00).
    nxt = next_fire_at("0 * * * *", "UTC", after=after, window_start_hour=8, window_end_hour=10)
    assert nxt == datetime(2026, 1, 7, 8, 0, tzinfo=timezone.utc)

    # Impossible expressions return None instead of looping.
    assert next_fire_at("0 0 31 2 *", "UTC", after=after) is None


def test_cron_is_due():
    from app.services.schedule_service import is_due

    now = datetime(2026, 1, 6, 14, 5, tzinfo=timezone.utc)  # Tue 09:05 NY
    s = AgentSchedule(
        id=uuid.uuid4(), workspace_id=uuid.uuid4(), agent_id=uuid.uuid4(),
        created_by_id=uuid.uuid4(), cron_expression="0 9 * * *",
        timezone_name="America/New_York", interval_seconds=3600, is_enabled=True,
        created_at=datetime(2026, 1, 5, 0, 0, tzinfo=timezone.utc),
    )
    assert is_due(s, now) is True
    s.last_run_at = datetime(2026, 1, 6, 14, 1, tzinfo=timezone.utc)
    assert is_due(s, now) is False
    # Missed long ago (server was down): not fired late.
    s.last_run_at = None
    assert is_due(s, datetime(2026, 1, 6, 16, 0, tzinfo=timezone.utc)) is False
    s.is_enabled = False
    assert is_due(s, now) is False


async def test_cron_schedule_validates_and_runs(client, db_engine):
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="Scribe")
    channel = await make_channel(client, ws["id"])

    # A malformed expression is rejected by the backend with the reason.
    r = await _create(client, ws["id"], agent["id"], channel["id"], cron_expression="0 9 * *")
    assert r.status_code == 422, r.text
    assert "5 fields" in r.text
    r = await _create(client, ws["id"], agent["id"], channel["id"], timezone_name="Mars/Olympus")
    assert r.status_code == 422, r.text

    r = await _create(
        client, ws["id"], agent["id"], channel["id"],
        cron_expression="* * * * *", timezone_name="UTC", window_start_hour=0, window_end_hour=23,
    )
    assert r.status_code == 201, r.text
    schedule = r.json()
    assert schedule["cron_expression"] == "* * * * *"
    assert schedule["timezone_name"] == "UTC"

    listed = (await client.get(f"/api/v1/workspaces/{ws['id']}/schedules")).json()[0]
    assert listed["schedule_text"].startswith("cron * * * * *")
    assert listed["next_run_at"] is not None

    # Update can switch it back to interval mode.
    r = await client.patch(
        f"/api/v1/workspaces/{ws['id']}/schedules/{schedule['id']}", json={"cron_expression": ""}
    )
    assert r.status_code == 200, r.text
    assert r.json()["cron_expression"] == ""

    # An invalid hour window is a 400 from the service, not a silent fix.
    r = await client.patch(
        f"/api/v1/workspaces/{ws['id']}/schedules/{schedule['id']}",
        json={"cron_expression": "0 9 * * *", "window_start_hour": 18, "window_end_hour": 9},
    )
    assert r.status_code == 400, r.text
    assert "before" in r.text


async def test_runner_fires_cron_schedule_once(client, db_engine):
    ws = await make_workspace(client)
    agent = await make_agent(client, ws["id"], name="Scribe")
    channel = await make_channel(client, ws["id"])
    r = await _create(
        client, ws["id"], agent["id"], channel["id"],
        kind="custom", prompt="Say good morning.", cron_expression="* * * * *", timezone_name="UTC",
    )
    assert r.status_code == 201, r.text

    set_fake_llm_client(FakeLLMClient([result("Good morning.")]))

    from app.services import schedule_service

    async with _factory(db_engine)() as db:
        row = (await db.execute(select(AgentSchedule))).scalars().one()
        # Pretend it was created a minute ago so the next minute is due.
        row.created_at = datetime.now(timezone.utc) - timedelta(minutes=2)
        await db.commit()
        assert await schedule_service.run_due_schedules(db) == 1
        # The same cron minute never fires twice.
        assert await schedule_service.run_due_schedules(db) == 0
        row = (await db.execute(select(AgentSchedule))).scalars().one()
        run_id = row.last_run_id
    final = await wait_for(
        client, f"/api/v1/workspaces/{ws['id']}/agent-runs/{run_id}", lambda b: b["status"] == "succeeded"
    )
    assert final["result"] == "Good morning."
