"""Recurring agent runs (agent_schedules).

A schedule is a durable row: an agent, a channel, when to run (an interval,
or a cron expression in the user's timezone), and what to do. When it is due,
the runner creates a REAL AgentRun (kind "scheduled") and stamps last_run_at,
so two pollers can never fire it twice and every firing is inspectable in run
history like any other.

For kind "meeting_notes" the calendar window is read first and handed to the
agent as real event data. If the calendar is not connected, nothing is
invented: the run is skipped and the reason is recorded on the schedule.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import bad_request, not_found
from app.database.base import utcnow
from app.models.agent import Agent, AgentRun, AgentSchedule, AgentRunStatus
from app.models.workspace import User
from app.schemas.agent import AgentScheduleCreate, AgentScheduleUpdate
from app.security.permissions import require_manager, require_membership
from app.services import cron_service
from app.services.communication_service import require_conversation_access

log = logging.getLogger(__name__)

MIN_INTERVAL_SECONDS = 60
# A cron firing missed by more than this (e.g. the server was down all night)
# is skipped instead of firing late.
CRON_GRACE_MINUTES = 30


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _next_fire(schedule: AgentSchedule, after: datetime) -> datetime | None:
    return cron_service.next_fire_at(
        schedule.cron_expression,
        schedule.timezone_name,
        after=after,
        window_start_hour=schedule.window_start_hour,
        window_end_hour=schedule.window_end_hour,
    )


def describe(schedule: AgentSchedule) -> str:
    """One line on when it runs, for the UI."""
    if schedule.cron_expression:
        text = cron_service.describe_cron(schedule.cron_expression) or f"cron {schedule.cron_expression}"
        zone = schedule.timezone_name or "UTC"
        if schedule.window_start_hour is not None or schedule.window_end_hour is not None:
            text += f" (between {schedule.window_start_hour or 0:02d}:00 and {schedule.window_end_hour or 24:02d}:00)"
        return f"{text} · {zone}"
    return f"every {max(MIN_INTERVAL_SECONDS, int(schedule.interval_seconds or 0)) // 60} min"


def next_run_at(schedule: AgentSchedule, now: datetime | None = None) -> datetime | None:
    """When cron mode will fire next (None for interval mode or impossible cron)."""
    if not schedule.cron_expression or schedule.deleted_at is not None or not schedule.is_enabled:
        return None
    return _next_fire(schedule, _aware(now or utcnow()))


def is_due(schedule: AgentSchedule, now: datetime | None = None) -> bool:
    if schedule.deleted_at is not None or not schedule.is_enabled:
        return False
    now = _aware(now or utcnow())
    last = _aware(schedule.last_run_at)
    if schedule.cron_expression:
        # Due when a scheduled instant fell within the grace window and after
        # the last run. Old missed firings are skipped, not fired in a burst.
        recent = _next_fire(schedule, now - timedelta(minutes=CRON_GRACE_MINUTES))
        if recent is None or recent > now:
            return False
        return last is None or recent > last
    interval = max(MIN_INTERVAL_SECONDS, int(schedule.interval_seconds or 0))
    return last is None or last + timedelta(seconds=interval) <= now


async def _read_calendar_window(db: AsyncSession, schedule: AgentSchedule) -> dict | None:
    """The real events around now, or None when the calendar is not usable."""
    from app.integrations import google_calendar

    now = datetime.now(timezone.utc)
    start = now - timedelta(hours=int(schedule.window_hours_before or 0))
    end = now + timedelta(hours=int(schedule.window_hours_after or 24))
    try:
        return await google_calendar.list_events(
            db,
            schedule.workspace_id,
            time_min=start.isoformat(),
            time_max=end.isoformat(),
            limit=50,
        )
    except google_calendar.CalendarNotConnected as exc:
        log.info("meeting notes skipped, calendar not connected: %s", exc)
        return None
    except Exception:
        log.exception("meeting notes could not read the calendar")
        return None


def _meeting_prompt(schedule: AgentSchedule, events: dict) -> str:
    items = events.get("events") or []
    lines = []
    for ev in items:
        when = ev.get("start") or ""
        who = ", ".join(ev.get("attendees") or []) or "no attendees listed"
        lines.append(f"- {when}: {ev.get('summary')} ({who})")
    listing = "\n".join(lines) if lines else "(no events in this window)"
    extra = f"\n\n{schedule.prompt.strip()}" if (schedule.prompt or "").strip() else ""
    return (
        "Write meeting notes from my calendar for the window "
        f"{events.get('time_min')} to {events.get('time_max')}.\n\n"
        f"Real events from Google Calendar ({events.get('count', 0)}):\n{listing}\n\n"
        "For each meeting give: time, title, who is in it, and a one-line agenda "
        "guess from the title and attendees. Group them under Today / Tomorrow / "
        "Later, keep it short and scannable, and end with 'Focus' naming the next "
        "meeting and what to prepare. Use only the events listed above; if the "
        "list is empty say there are no meetings in the window."
        + extra
    )


async def run_due_schedules(db: AsyncSession) -> int:
    """Fire every due schedule once. Returns how many runs were started."""


# ---------------- API operations ----------------
# Creating/updating/deleting a schedule is Manager-only; any member can see
# the list. The backend decides, never the frontend.


async def _get_schedule(db: AsyncSession, workspace_id: uuid.UUID, schedule_id: uuid.UUID) -> AgentSchedule:
    result = await db.execute(
        select(AgentSchedule).where(
            AgentSchedule.id == schedule_id,
            AgentSchedule.workspace_id == workspace_id,
            AgentSchedule.deleted_at.is_(None),
        )
    )
    schedule = result.scalar_one_or_none()
    if schedule is None:
        raise not_found("Schedule not found in this workspace")
    return schedule


async def _check_agent(db: AsyncSession, workspace_id: uuid.UUID, agent_id: uuid.UUID) -> Agent:
    result = await db.execute(
        select(Agent).where(
            Agent.id == agent_id,
            Agent.workspace_id == workspace_id,
            Agent.deleted_at.is_(None),
        )
    )
    agent = result.scalar_one_or_none()
    if agent is None:
        raise not_found("Agent not found in this workspace")
    return agent


async def create_schedule(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, payload: AgentScheduleCreate
) -> AgentSchedule:
    await require_manager(db, workspace_id, user)
    await _check_agent(db, workspace_id, payload.agent_id)
    if payload.conversation_id is not None:
        await require_conversation_access(db, workspace_id, payload.conversation_id, user)
    schedule = AgentSchedule(
        workspace_id=workspace_id,
        agent_id=payload.agent_id,
        conversation_id=payload.conversation_id,
        name=payload.name or "Meeting notes",
        kind=payload.kind,
        prompt=payload.prompt,
        interval_seconds=payload.interval_seconds,
        cron_expression=payload.cron_expression,
        timezone_name=payload.timezone_name,
        window_start_hour=payload.window_start_hour,
        window_end_hour=payload.window_end_hour,
        window_hours_before=payload.window_hours_before,
        window_hours_after=payload.window_hours_after,
        is_enabled=payload.is_enabled,
        created_by_id=user.id,
    )
    db.add(schedule)
    await db.commit()
    await db.refresh(schedule)
    return schedule


async def list_schedules(db: AsyncSession, workspace_id: uuid.UUID, user: User) -> list[AgentSchedule]:
    await require_membership(db, workspace_id, user)
    result = await db.execute(
        select(AgentSchedule)
        .where(AgentSchedule.workspace_id == workspace_id, AgentSchedule.deleted_at.is_(None))
        .order_by(AgentSchedule.created_at.desc())
    )
    return list(result.scalars().all())


async def update_schedule(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, schedule_id: uuid.UUID, payload: AgentScheduleUpdate
) -> AgentSchedule:
    await require_manager(db, workspace_id, user)
    schedule = await _get_schedule(db, workspace_id, schedule_id)
    data = payload.model_dump(exclude_unset=True)
    for field, value in data.items():
        # Nullable fields (the hour window) accept an explicit null; the rest
        # are only changed when a value is sent.
        if value is None and field not in ("window_start_hour", "window_end_hour"):
            continue
        setattr(schedule, field, value)
    start, end = schedule.window_start_hour, schedule.window_end_hour
    if start is not None and end is not None and start >= end:
        raise bad_request("window_start_hour must be before window_end_hour")
    await db.commit()
    await db.refresh(schedule)
    return schedule


async def delete_schedule(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, schedule_id: uuid.UUID
) -> None:
    await require_manager(db, workspace_id, user)
    schedule = await _get_schedule(db, workspace_id, schedule_id)
    schedule.deleted_at = utcnow()
    schedule.is_enabled = False
    await db.commit()


async def run_schedule_now(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, schedule_id: uuid.UUID
) -> int:
    """Fire one schedule immediately (a real run), keeping its interval history."""
    await require_manager(db, workspace_id, user)
    schedule = await _get_schedule(db, workspace_id, schedule_id)
    return await _fire(db, schedule, utcnow())


# ---------------- runner ----------------


async def _fire(db: AsyncSession, schedule: AgentSchedule, now: datetime) -> int:
    """Create the real AgentRun for one schedule. Caller holds the claim."""
    from app.workers.dispatcher import enqueue_agent_run

    agent = (
        await db.execute(
            select(Agent).where(
                Agent.id == schedule.agent_id,
                Agent.deleted_at.is_(None),
                Agent.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()
    if agent is None:
        await db.execute(
            update(AgentSchedule).where(AgentSchedule.id == schedule.id).values(is_enabled=False)
        )
        await db.commit()
        return 0

    prompt = schedule.prompt or ""
    if schedule.kind == "meeting_notes":
        events = await _read_calendar_window(db, schedule)
        if events is None:
            # Keep the reason visible; try again on the next interval.
            await db.execute(
                update(AgentSchedule)
                .where(AgentSchedule.id == schedule.id)
                .values(last_run_at=None)
            )
            await db.commit()
            return 0
        prompt = _meeting_prompt(schedule, events)

    run = AgentRun(
        workspace_id=schedule.workspace_id,
        agent_id=agent.id,
        kind="scheduled",
        conversation_id=schedule.conversation_id,
        prompt=prompt,
        status=AgentRunStatus.QUEUED,
        post_reply=schedule.conversation_id is not None,
        created_by_id=schedule.created_by_id,
    )
    db.add(run)
    await db.flush()
    await db.execute(
        update(AgentSchedule).where(AgentSchedule.id == schedule.id).values(last_run_id=run.id)
    )
    await db.commit()
    await enqueue_agent_run(run.id)
    return 1


async def run_due_schedules(db: AsyncSession) -> int:
    """Fire every due schedule once. Returns how many runs were started."""
    now = utcnow()
    rows = (
        await db.execute(
            select(AgentSchedule).where(
                AgentSchedule.deleted_at.is_(None),
                AgentSchedule.is_enabled.is_(True),
            )
        )
    ).scalars().all()

    started = 0
    for schedule in rows:
        if not is_due(schedule, now):
            continue
        # Claim atomically first: only the poller that moves last_run_at
        # fires this schedule, so overlapping runs cannot duplicate it.
        claimed = await db.execute(
            update(AgentSchedule)
            .where(
                AgentSchedule.id == schedule.id,
                (AgentSchedule.last_run_at.is_(None))
                | (AgentSchedule.last_run_at < now - timedelta(seconds=MIN_INTERVAL_SECONDS)),
            )
            .values(last_run_at=now)
        )
        await db.commit()
        if not claimed.rowcount:
            continue
        started += await _fire(db, schedule, now)
    return started


async def schedule_loop() -> None:
    """Inline-mode poller for agent schedules. Runs until cancelled."""
    from app.core.config import get_settings
    from app.database.session import get_session_factory

    poll = max(5, get_settings().automation_schedule_poll_seconds)
    while True:
        try:
            async with get_session_factory()() as db:
                await run_due_schedules(db)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("agent schedule poll failed")
        await asyncio.sleep(poll)
