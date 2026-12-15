"""Phase 8 business logic: analytics from stored records, plus snapshots.

Reads require only workspace membership. Recording a snapshot is a Manager
action because it writes a durable row that other reports may compare against.

Nothing here caches a live number: a live report is recomputed on every call.
Snapshots exist only so trends can be read from what was actually recorded.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analytics import metrics as m
from app.analytics.pricing import rates_public
from app.core.config import get_settings
from app.core.errors import bad_request, not_found
from app.database.base import utcnow
from app.models.analytics import AnalyticsSnapshot, SnapshotPeriod
from app.models.workspace import User
from app.security.permissions import require_manager, require_membership
from app.services.workspace_service import record_activity

DEFAULT_DAYS = 30


async def overview(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    days: int | None = None,
) -> dict:
    await require_membership(db, workspace_id, user)
    window_days = days or DEFAULT_DAYS
    if window_days < 1 or window_days > 3650:
        raise bad_request("days must be between 1 and 3650")
    window_start, window_end = m.resolve_window(start, end, window_days)
    return await m.build_report(db, workspace_id, start=window_start, end=window_end)


async def snapshot_now(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    days: int | None = None,
    period: SnapshotPeriod = SnapshotPeriod.MANUAL,
) -> AnalyticsSnapshot:
    """Recompute the report and store exactly what was computed."""
    await require_manager(db, workspace_id, user)
    window_days = days or DEFAULT_DAYS
    window_start, window_end = m.resolve_window(start, end, window_days)
    report = await m.build_report(db, workspace_id, start=window_start, end=window_end)

    existing = None
    if period == SnapshotPeriod.DAILY:
        # One daily snapshot per workspace per calendar day (UTC).
        day_start = window_end.replace(hour=0, minute=0, second=0, microsecond=0)
        existing = (
            await db.execute(
                select(AnalyticsSnapshot).where(
                    AnalyticsSnapshot.workspace_id == workspace_id,
                    AnalyticsSnapshot.period == SnapshotPeriod.DAILY,
                    AnalyticsSnapshot.period_start == day_start,
                )
            )
        ).scalar_one_or_none()
        window_start = day_start

    if existing is not None:
        existing.period_end = window_end
        existing.metrics = report
        existing.generated_by_id = user.id
        existing.schema_version = m.SCHEMA_VERSION
        snapshot = existing
    else:
        snapshot = AnalyticsSnapshot(
            workspace_id=workspace_id,
            period=period,
            period_start=window_start,
            period_end=window_end,
            metrics=report,
            generated_by_id=user.id,
            schema_version=m.SCHEMA_VERSION,
        )
        db.add(snapshot)
    await db.flush()
    await record_activity(
        db, workspace_id, user.id, "analytics.snapshot", "analytics_snapshot", snapshot.id
    )
    await db.commit()
    await db.refresh(snapshot)
    return snapshot


async def list_snapshots(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    *,
    limit: int = 30,
    period: SnapshotPeriod | None = None,
) -> list[AnalyticsSnapshot]:
    await require_membership(db, workspace_id, user)
    stmt = select(AnalyticsSnapshot).where(AnalyticsSnapshot.workspace_id == workspace_id)
    if period is not None:
        stmt = stmt.where(AnalyticsSnapshot.period == period)
    stmt = stmt.order_by(AnalyticsSnapshot.period_start.desc()).limit(limit)
    return list((await db.execute(stmt)).scalars().all())


async def get_snapshot(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, snapshot_id: uuid.UUID
) -> AnalyticsSnapshot:
    await require_membership(db, workspace_id, user)
    row = (
        await db.execute(
            select(AnalyticsSnapshot).where(
                AnalyticsSnapshot.id == snapshot_id,
                AnalyticsSnapshot.workspace_id == workspace_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise not_found("Snapshot not found in this workspace")
    return row


async def delete_snapshot(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, snapshot_id: uuid.UUID
) -> None:
    await require_manager(db, workspace_id, user)
    row = await get_snapshot(db, workspace_id, user, snapshot_id)
    await db.delete(row)
    await db.commit()


async def trend(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    *,
    limit: int = 30,
) -> dict:
    """A series built only from recorded snapshots — no interpolation."""
    await require_membership(db, workspace_id, user)
    snapshots = await list_snapshots(db, workspace_id, user, limit=limit)
    snapshots.reverse()  # chronological

    points = []
    for snapshot in snapshots:
        payload = snapshot.metrics or {}
        tasks = payload.get("tasks") or {}
        comms = payload.get("communication") or {}
        agents = payload.get("agents") or {}
        knowledge = payload.get("knowledge") or {}
        cost = (agents.get("cost") or {}).get("cost")
        points.append(
            {
                "snapshot_id": str(snapshot.id),
                "period": snapshot.period.value,
                "start": snapshot.period_start.isoformat(),
                "end": snapshot.period_end.isoformat(),
                "schema_version": snapshot.schema_version,
                "tasks_completed": tasks.get("completed_in_window"),
                "tasks_open": tasks.get("open"),
                "messages": comms.get("messages_total"),
                "agent_messages": comms.get("agent_messages"),
                "agent_runs": agents.get("runs_total"),
                "documents": knowledge.get("documents"),
                # Carry the label through the trend so an estimate can never
                # be read as billing data in a chart.
                "estimated_cost": cost,
                "estimated_cost_label": (agents.get("cost") or {}).get("label"),
            }
        )

    note = None
    if not points:
        note = (
            "No snapshots have been recorded for this workspace. Trends are built "
            "only from recorded snapshots; record one with POST /analytics/snapshots."
        )
    return {"points": points, "count": len(points), "note": note}


async def analytics_status(
    db: AsyncSession, workspace_id: uuid.UUID, user: User
) -> dict:
    """Honest capability report: what can be measured and what cannot."""
    await require_membership(db, workspace_id, user)
    snapshots = (
        await db.execute(
            select(func.count(AnalyticsSnapshot.id)).where(
                AnalyticsSnapshot.workspace_id == workspace_id
            )
        )
    ).scalar_one()
    last = (
        await db.execute(
            select(func.max(AnalyticsSnapshot.period_start)).where(
                AnalyticsSnapshot.workspace_id == workspace_id
            )
        )
    ).scalar_one()
    pricing = rates_public()
    return {
        "schema_version": m.SCHEMA_VERSION,
        "default_window_days": DEFAULT_DAYS,
        "snapshots": {"count": int(snapshots or 0), "latest_period_start": last.isoformat() if last else None},
        "pricing": pricing,
        "cost_reporting": {
            "estimated_cost_available": pricing["configured"],
            "actual_billing_available": False,
            "note": (
                "Actual billing data is not ingested; AgentArena never reports a cost as "
                "billing. Only estimates from configured rates are produced."
            ),
        },
        "metrics_available": [
            "tasks (status, throughput, cycle time, overdue)",
            "projects (task counts and progress)",
            "communication (messages, human vs agent, daily series)",
            "agents (runs, success rate, tokens, latency, tools, cost estimate)",
            "knowledge (documents, chunks, embeddings, graph size)",
            "people (per-member contribution from real rows)",
            "integrations (connection health)",
        ],
        "notes": [
            "Every metric is computed from stored rows at request time.",
            "A null rate means no denominator existed; it is not a measured zero.",
            "Snapshot-based trends contain only what was recorded — nothing back-filled.",
        ],
    }
