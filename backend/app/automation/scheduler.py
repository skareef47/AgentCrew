"""Scheduled routine runner (Phase 9 extension).

Rules with trigger=schedule fire on an interval from schedule_config:
    {"interval_seconds": 3600}
A missing/invalid interval, or one below the configured minimum, is treated
as disabled — a routine must never spin in a tight loop.

The runner polls enabled schedule rules and publishes a real execution for
each due one (same durable AutomationExecution rows, same engine, same
approval/retry/loop rules as event-triggered runs). In inline mode it runs
as an asyncio task started by the app lifespan; in ARQ mode the same poll
runs via the worker (see app.workers.dispatcher.run_scheduled_routines).
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.database.base import utcnow
from app.models.automation import Automation, AutomationTrigger

log = logging.getLogger(__name__)


def interval_for(rule: Automation) -> int | None:
    raw = (rule.schedule_config or {}).get("interval_seconds")
    try:
        seconds = int(raw) if raw is not None else 0
    except (TypeError, ValueError):
        return None
    minimum = get_settings().automation_schedule_min_interval_seconds
    if seconds < minimum:
        return None
    return seconds


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


async def due_rules(db: AsyncSession, now: datetime | None = None) -> list[Automation]:
    """Enabled schedule rules whose interval has elapsed since their last run."""
    now = now or utcnow()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    rules = (
        await db.execute(
            select(Automation).where(
                Automation.trigger == AutomationTrigger.SCHEDULE,
                Automation.is_enabled.is_(True),
                Automation.deleted_at.is_(None),
            )
        )
    ).scalars().all()

    due: list[Automation] = []
    for rule in rules:
        interval = interval_for(rule)
        if interval is None:
            continue
        last = _aware(rule.last_run_at)
        if last is None or last + timedelta(seconds=interval) <= now:
            due.append(rule)
    return due


async def run_due_routines(db: AsyncSession) -> int:
    """Publish one execution per due rule. Returns how many were queued."""
    from app.automation import events as event_mod

    due = await due_rules(db)
    queued = 0
    for rule in due:
        executions = await event_mod.publish(
            db,
            rule.workspace_id,
            AutomationTrigger.SCHEDULE.value,
            {"routine": {"id": str(rule.id), "name": rule.name}},
            actor_id=None,
            depth=1,
        )
        if executions:
            queued += len(executions)
            # Stamp last_run_at atomically-ish so the next poll doesn't refire
            # before the execution itself updates it.
            await db.execute(
                update(Automation)
                .where(Automation.id == rule.id)
                .values(last_run_at=utcnow())
            )
            await db.commit()
    return queued


async def routine_loop() -> None:
    """Inline-mode poller. Runs until cancelled (app shutdown)."""
    from app.database.session import get_session_factory

    poll = max(5, get_settings().automation_schedule_poll_seconds)
    while True:
        try:
            factory = get_session_factory()
            async with factory() as db:
                await run_due_routines(db)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("scheduled routine poll failed")
        await asyncio.sleep(poll)
