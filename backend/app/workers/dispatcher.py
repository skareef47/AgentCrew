"""Durable background execution via ARQ (Phases 5–6).

Run/document rows are persisted before enqueue, so queued work survives
restarts: the API commits the row in a queued state, then either enqueues
here (mode "arq") or schedules an in-process asyncio task (mode "inline",
dev/tests). The worker functions are thin wrappers around the same engines
used inline — behaviour is identical, only durability differs.

Start the worker:  arq app.workers.dispatcher.WorkerSettings
"""
from __future__ import annotations

import asyncio
import uuid

from arq import create_pool, cron as _arq_cron
from arq.connections import RedisSettings

from app.agents.engine import dispatch_agent_run_async
from app.core.config import get_settings
from app.orchestration.swarm import dispatch_swarm_run_async

_pool = None


async def _get_pool():
    global _pool
    if _pool is None:
        settings = get_settings()
        _pool = await create_pool(RedisSettings.from_dsn(settings.redis_url))
    return _pool


async def enqueue_agent_run(run_id: uuid.UUID) -> None:
    settings = get_settings()
    if settings.agent_execution_mode == "arq":
        pool = await _get_pool()
        await pool.enqueue_job("run_agent", str(run_id))
    else:
        asyncio.create_task(dispatch_agent_run_async(run_id))


async def enqueue_swarm_run(swarm_run_id: uuid.UUID) -> None:
    settings = get_settings()
    if settings.agent_execution_mode == "arq":
        pool = await _get_pool()
        await pool.enqueue_job("run_swarm", str(swarm_run_id))
    else:
        asyncio.create_task(dispatch_swarm_run_async(swarm_run_id))


async def enqueue_document_processing(document_id: uuid.UUID) -> None:
    from app.company_brain.pipeline import dispatch_document_processing

    settings = get_settings()
    if settings.agent_execution_mode == "arq":
        pool = await _get_pool()
        await pool.enqueue_job("run_document", str(document_id))
    else:
        asyncio.create_task(dispatch_document_processing(document_id))


async def enqueue_automation_execution(execution_id: uuid.UUID) -> None:
    from app.automation.engine import dispatch_execution_async

    settings = get_settings()
    if settings.agent_execution_mode == "arq":
        pool = await _get_pool()
        await pool.enqueue_job("run_automation", str(execution_id))
    else:
        asyncio.create_task(dispatch_execution_async(execution_id))


async def run_agent(ctx, run_id: str) -> None:
    await dispatch_agent_run_async(uuid.UUID(run_id))


async def run_swarm(ctx, swarm_run_id: str) -> None:
    await dispatch_swarm_run_async(uuid.UUID(swarm_run_id))


async def run_document(ctx, document_id: str) -> None:
    from app.company_brain.pipeline import dispatch_document_processing

    await dispatch_document_processing(uuid.UUID(document_id))


async def run_automation(ctx, execution_id: str) -> None:
    from app.automation.engine import dispatch_execution_async

    await dispatch_execution_async(uuid.UUID(execution_id))


async def run_scheduled_routines(ctx) -> None:
    """ARQ cron entry point (see WorkerSettings.cron_jobs)."""
    from app.automation.scheduler import run_due_routines
    from app.database.session import get_session_factory

    async with get_session_factory()() as db:
        await run_due_routines(db)


async def run_agent_schedules(ctx) -> None:
    """ARQ cron entry point for agent_schedules (meeting notes etc.)."""
    from app.database.session import get_session_factory
    from app.services.schedule_service import run_due_schedules

    async with get_session_factory()() as db:
        await run_due_schedules(db)


async def run_approval_pushes(ctx) -> None:
    """ARQ cron entry point: push pending approvals to Managers' phones."""
    from app.database.session import get_session_factory
    from app.services.approval_notifier import notify_pending_approvals

    async with get_session_factory()() as db:
        await notify_pending_approvals(db)


class WorkerSettings:
    functions = [
        run_agent,
        run_swarm,
        run_document,
        run_automation,
        run_scheduled_routines,
        run_agent_schedules,
        run_approval_pushes,
    ]
    # ARQ cron() objects, not bare functions: poll due routines and agent
    # schedules every minute. (Bare functions in cron_jobs are silently
    # ignored by ARQ.)
    cron_jobs = [
        _arq_cron(run_scheduled_routines, minute=set(range(60))),
        _arq_cron(run_agent_schedules, minute=set(range(60))),
        _arq_cron(run_approval_pushes, second={0, 30}),
    ]
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    max_jobs = 10
    job_timeout = 900
    keep_result = 3600
