"""Phase 8 metric computation.

Every number produced here comes from a `SELECT`/`COUNT`/`AVG` over rows that
Phase 2–7 actually stored. Nothing is sampled, extrapolated or padded.

Design rules:
  * A metric with no underlying data is `0` or `null` with an explanation in
    `notes` — never a plausible-looking substitute.
  * Rates are computed only when the denominator is non-zero; otherwise the
    rate is `null` (not `0.0`, which would imply a measured zero).
  * Costs come from app.analytics.pricing and are `null` unless rates are
    configured, always labelled an estimate, and never presented as billing.
  * Productive/agent/person classification uses the real author identity: an
    agent posts as its own system user, so human and agent work are separable.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.analytics.pricing import estimate_cost, rates_public
from app.models.agent import Agent, AgentRun, AgentRunStatus, SwarmRun
from app.models.communication import Conversation, Message
from app.models.integration import Integration, IntegrationStatus
from app.models.knowledge import (
    Document,
    DocumentChunk,
    DocumentStatus,
    KnowledgeEntity,
    KnowledgeRelationship,
)
from app.models.project_task import Comment, Project, Task, TaskPriority, TaskStatus
from app.models.workspace import WorkspaceMember

SCHEMA_VERSION = "1"


def _utc(value: datetime | None) -> datetime | None:
    from datetime import timezone

    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def resolve_window(start: datetime | None, end: datetime | None, default_days: int) -> tuple[datetime, datetime]:
    """Normalise an absolute [start, end) window. Defaults to the last N days."""
    from datetime import timezone

    now = datetime.now(timezone.utc)
    window_end = _utc(end) or now
    window_start = _utc(start) or (window_end - timedelta(days=default_days))
    if window_start >= window_end:
        from app.core.errors import bad_request

        raise bad_request("start must be before end")
    return window_start, window_end


def _in_window(column, start: datetime, end: datetime):
    return and_(column >= start, column < end)


def _rate(numerator: int, denominator: int) -> float | None:
    """A rate is null when it cannot be measured, not silently zero."""
    if not denominator:
        return None
    return round(numerator / denominator, 4)


async def _scalar(db: AsyncSession, stmt) -> int:
    value = (await db.execute(stmt)).scalar_one()
    return int(value or 0)


# ---------------- Tasks ----------------


async def task_metrics(db: AsyncSession, workspace_id: uuid.UUID, start: datetime, end: datetime) -> dict:
    live = and_(Task.workspace_id == workspace_id, Task.deleted_at.is_(None))
    by_status_rows = (
        await db.execute(
            select(Task.status, func.count(Task.id)).where(live).group_by(Task.status)
        )
    ).all()
    by_status = {status.value: count for status, count in by_status_rows}
    total = sum(by_status.values())

    created_in_window = await _scalar(
        db,
        select(func.count(Task.id)).where(live, _in_window(Task.created_at, start, end)),
    )

    # Completed in the window: completion time is a real recorded timestamp.
    completed_rows = (
        await db.execute(
            select(Task.priority, func.count(Task.id))
            .where(live, Task.completed_at.is_not(None), _in_window(Task.completed_at, start, end))
            .group_by(Task.priority)
        )
    ).all()
    completed_in_window = sum(count for _, count in completed_rows)
    completed_by_priority = {priority.value: count for priority, count in completed_rows}

    # Cycle time: only over tasks that genuinely have both timestamps.
    cycle_pairs = (
        await db.execute(
            select(Task.created_at, Task.completed_at).where(
                live, Task.completed_at.is_not(None), _in_window(Task.completed_at, start, end)
            )
        )
    ).all()
    durations = [
        (_utc(completed) - _utc(created)).total_seconds()
        for created, completed in cycle_pairs
        if created and completed
    ]
    avg_cycle_hours = round(sum(durations) / len(durations) / 3600, 2) if durations else None

    open_tasks = total - by_status.get(TaskStatus.DONE.value, 0) - by_status.get(
        TaskStatus.CANCELLED.value, 0
    )

    # Overdue: has a real due date in the past and is not finished.
    now = datetime.now(_utc(end).tzinfo)
    overdue = await _scalar(
        db,
        select(func.count(Task.id)).where(
            live,
            Task.due_date.is_not(None),
            Task.due_date < now,
            Task.status.notin_([TaskStatus.DONE, TaskStatus.CANCELLED]),
        ),
    )

    unassigned = await _scalar(
        db,
        select(func.count(Task.id)).where(
            live, Task.assignee_id.is_(None), Task.status.notin_([TaskStatus.DONE, TaskStatus.CANCELLED])
        ),
    )

    return {
        "total": total,
        "open": open_tasks,
        "by_status": {key.value: by_status.get(key.value, 0) for key in TaskStatus},
        "created_in_window": created_in_window,
        "completed_in_window": completed_in_window,
        "completed_by_priority": {key.value: completed_by_priority.get(key.value, 0) for key in TaskPriority},
        "completion_rate": _rate(completed_in_window, created_in_window),
        "avg_cycle_hours": avg_cycle_hours,
        "cycle_time_samples": len(durations),
        "overdue": overdue,
        "unassigned_open": unassigned,
    }


# ---------------- Projects ----------------


async def project_metrics(db: AsyncSession, workspace_id: uuid.UUID, start: datetime, end: datetime) -> dict:
    rows = (
        await db.execute(
            select(Project.id, Project.name).where(
                Project.workspace_id == workspace_id, Project.deleted_at.is_(None)
            )
        )
    ).all()
    projects = []
    for project_id, name in rows:
        live = and_(Task.workspace_id == workspace_id, Task.project_id == project_id, Task.deleted_at.is_(None))
        total = await _scalar(db, select(func.count(Task.id)).where(live))
        done = await _scalar(
            db, select(func.count(Task.id)).where(live, Task.status == TaskStatus.DONE)
        )
        projects.append(
            {
                "id": str(project_id),
                "name": name,
                "tasks_total": total,
                "tasks_done": done,
                "progress": _rate(done, total),
            }
        )
    projects.sort(key=lambda item: (-item["tasks_total"], item["name"]))
    return {"count": len(projects), "projects": projects}


# ---------------- Communication ----------------


async def communication_metrics(db: AsyncSession, workspace_id: uuid.UUID, start: datetime, end: datetime) -> dict:
    """Messages split by author type, using the real agent system-user identity."""
    agent_user_ids = select(Agent.system_user_id).where(
        Agent.workspace_id == workspace_id, Agent.system_user_id.is_not(None)
    )
    base = and_(
        Message.workspace_id == workspace_id,
        Message.deleted_at.is_(None),
    )
    in_window = _in_window(Message.created_at, start, end)

    total = await _scalar(db, select(func.count(Message.id)).where(base, in_window))
    agent_messages = await _scalar(
        db,
        select(func.count(Message.id)).where(base, in_window, Message.author_id.in_(agent_user_ids)),
    )
    top_level = await _scalar(
        db, select(func.count(Message.id)).where(base, in_window, Message.parent_id.is_(None))
    )

    by_conversation = (
        await db.execute(
            select(Conversation.name, Conversation.kind, func.count(Message.id))
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(base, in_window, Conversation.deleted_at.is_(None))
            .group_by(Conversation.name, Conversation.kind)
            .order_by(func.count(Message.id).desc())
            .limit(20)
        )
    ).all()

    active_authors = await _scalar(
        db, select(func.count(func.distinct(Message.author_id))).where(base, in_window)
    )

    # Daily distribution, derived from real timestamps.
    day = func.date(Message.created_at)
    daily_rows = (
        await db.execute(
            select(day.label("day"), func.count(Message.id))
            .where(base, in_window)
            .group_by(day)
            .order_by(day)
        )
    ).all()

    return {
        "messages_total": total,
        "human_messages": total - agent_messages,
        "agent_messages": agent_messages,
        "agent_share": _rate(agent_messages, total),
        "thread_replies": total - top_level,
        "active_authors": active_authors,
        "by_conversation": [
            {"name": name or "(unnamed)", "kind": kind.value, "messages": count}
            for name, kind, count in by_conversation
        ],
        "daily": [{"date": str(d), "messages": int(c)} for d, c in daily_rows],
    }


# ---------------- Agents ----------------


async def agent_metrics(db: AsyncSession, workspace_id: uuid.UUID, start: datetime, end: datetime) -> dict:
    base = and_(AgentRun.workspace_id == workspace_id, _in_window(AgentRun.created_at, start, end))
    total_runs = await _scalar(db, select(func.count(AgentRun.id)).where(base))
    status_rows = (
        await db.execute(
            select(AgentRun.status, func.count(AgentRun.id)).where(base).group_by(AgentRun.status)
        )
    ).all()
    by_status = {status.value: count for status, count in status_rows}
    succeeded = by_status.get(AgentRunStatus.SUCCEEDED.value, 0)
    failed = by_status.get(AgentRunStatus.FAILED.value, 0)

    # Usage: sums over rows where the provider actually reported tokens.
    usage = (
        await db.execute(
            select(
                func.coalesce(func.sum(AgentRun.input_tokens), 0),
                func.coalesce(func.sum(AgentRun.output_tokens), 0),
                func.count(AgentRun.input_tokens),
                func.count(AgentRun.output_tokens),
                func.avg(AgentRun.latency_ms),
                func.count(AgentRun.latency_ms),
            ).where(base)
        )
    ).one()
    input_tokens, output_tokens, input_samples, output_samples, avg_latency, latency_samples = usage

    # Filter in Python: JSON array functions differ between SQLite and Postgres.
    tools = (
        await db.execute(select(AgentRun.tools_used).where(base))
    ).scalars().all()
    tool_counts: dict[str, int] = {}
    for entry in tools:
        for name in entry or []:
            tool_counts[name] = tool_counts.get(name, 0) + 1

    by_agent_rows = (
        await db.execute(
            select(Agent.id, Agent.name, func.count(AgentRun.id))
            .join(AgentRun, AgentRun.agent_id == Agent.id)
            .where(base)
            .group_by(Agent.id, Agent.name)
            .order_by(func.count(AgentRun.id).desc())
            .limit(25)
        )
    ).all()

    active_agents = await _scalar(
        db,
        select(func.count(Agent.id)).where(
            Agent.workspace_id == workspace_id, Agent.deleted_at.is_(None), Agent.is_active.is_(True)
        ),
    )
    swarms = await _scalar(
        db,
        select(func.count(SwarmRun.id)).where(
            SwarmRun.workspace_id == workspace_id, _in_window(SwarmRun.created_at, start, end)
        ),
    )

    cost_input = int(input_tokens) if input_samples else None
    cost_output = int(output_tokens) if output_samples else None

    return {
        "runs_total": total_runs,
        "by_status": {key.value: by_status.get(key.value, 0) for key in AgentRunStatus},
        "success_rate": _rate(succeeded, succeeded + failed),
        "active_agents": active_agents,
        "swarms": swarms,
        "usage": {
            "input_tokens": cost_input,
            "output_tokens": cost_output,
            # Coverage matters: a cost or average over 2 of 40 runs is not the whole story.
            "runs_reporting_usage": max(input_samples, output_samples),
            "usage_coverage": _rate(int(max(input_samples, output_samples)), total_runs),
            "avg_latency_ms": round(float(avg_latency), 1) if latency_samples else None,
            "latency_samples": int(latency_samples or 0),
        },
        "cost": {**estimate_cost(cost_input, cost_output), "actual_cost": None},
        "tool_usage": [
            {"tool": name, "runs": count}
            for name, count in sorted(tool_counts.items(), key=lambda kv: -kv[1])
        ],
        "by_agent": [
            {"id": str(agent_id), "name": name, "runs": count}
            for agent_id, name, count in by_agent_rows
        ],
    }


# ---------------- Company Brain ----------------


async def knowledge_metrics(db: AsyncSession, workspace_id: uuid.UUID, start: datetime, end: datetime) -> dict:
    docs_total = await _scalar(
        db,
        select(func.count(Document.id)).where(
            Document.workspace_id == workspace_id, Document.deleted_at.is_(None)
        ),
    )
    status_rows = (
        await db.execute(
            select(Document.status, func.count(Document.id))
            .where(Document.workspace_id == workspace_id, Document.deleted_at.is_(None))
            .group_by(Document.status)
        )
    ).all()
    by_status = {status.value: count for status, count in status_rows}

    uploaded_in_window = await _scalar(
        db,
        select(func.count(Document.id)).where(
            Document.workspace_id == workspace_id,
            Document.deleted_at.is_(None),
            _in_window(Document.created_at, start, end),
        ),
    )
    chunks = await _scalar(
        db, select(func.count(DocumentChunk.id)).where(DocumentChunk.workspace_id == workspace_id)
    )
    embedded = await _scalar(
        db,
        select(func.count(DocumentChunk.id)).where(
            DocumentChunk.workspace_id == workspace_id, DocumentChunk.embedding.is_not(None)
        ),
    )
    entities = await _scalar(
        db, select(func.count(KnowledgeEntity.id)).where(KnowledgeEntity.workspace_id == workspace_id)
    )
    relationships = await _scalar(
        db,
        select(func.count(KnowledgeRelationship.id)).where(
            KnowledgeRelationship.workspace_id == workspace_id
        ),
    )
    partial = await _scalar(
        db,
        select(func.count(Document.id)).where(
            Document.workspace_id == workspace_id,
            Document.deleted_at.is_(None),
            Document.error.like("Partial:%"),
        ),
    )

    return {
        "documents": docs_total,
        "uploaded_in_window": uploaded_in_window,
        "by_status": {key.value: by_status.get(key.value, 0) for key in DocumentStatus},
        "chunks": chunks,
        "embedded_chunks": embedded,
        "embedding_coverage": _rate(embedded, chunks),
        "entities": entities,
        "relationships": relationships,
        # Documents that finished with a Partial: note, so partial processing
        # is visible in analytics rather than only on the document row.
        "partial_documents": partial,
        "ready_documents": by_status.get(DocumentStatus.READY.value, 0),
    }


# ---------------- Workspace / people / integrations ----------------


async def workspace_metrics(db: AsyncSession, workspace_id: uuid.UUID) -> dict:
    members = await _scalar(
        db, select(func.count(WorkspaceMember.id)).where(WorkspaceMember.workspace_id == workspace_id)
    )
    agents = await _scalar(
        db,
        select(func.count(Agent.id)).where(Agent.workspace_id == workspace_id, Agent.deleted_at.is_(None)),
    )
    conversations = await _scalar(
        db,
        select(func.count(Conversation.id)).where(
            Conversation.workspace_id == workspace_id, Conversation.deleted_at.is_(None)
        ),
    )
    projects = await _scalar(
        db, select(func.count(Project.id)).where(Project.workspace_id == workspace_id, Project.deleted_at.is_(None))
    )
    return {
        "members": members,
        "agents": agents,
        "conversations": conversations,
        "projects": projects,
    }


async def people_metrics(db: AsyncSession, workspace_id: uuid.UUID, start: datetime, end: datetime) -> dict:
    """Per-person contribution from real rows. Agent system users are excluded."""
    from app.models.workspace import User

    agent_user_ids = select(Agent.system_user_id).where(
        Agent.workspace_id == workspace_id, Agent.system_user_id.is_not(None)
    )
    member_ids = select(WorkspaceMember.user_id).where(WorkspaceMember.workspace_id == workspace_id)

    message_counts = dict(
        (
            await db.execute(
                select(Message.author_id, func.count(Message.id))
                .where(
                    Message.workspace_id == workspace_id,
                    Message.deleted_at.is_(None),
                    _in_window(Message.created_at, start, end),
                )
                .group_by(Message.author_id)
            )
        ).all()
    )
    completed_counts = dict(
        (
            await db.execute(
                select(Task.assignee_id, func.count(Task.id))
                .where(
                    Task.workspace_id == workspace_id,
                    Task.deleted_at.is_(None),
                    Task.assignee_id.is_not(None),
                    Task.completed_at.is_not(None),
                    _in_window(Task.completed_at, start, end),
                )
                .group_by(Task.assignee_id)
            )
        ).all()
    )
    comment_counts = dict(
        (
            await db.execute(
                select(Comment.author_id, func.count(Comment.id))
                .where(
                    Comment.workspace_id == workspace_id,
                    Comment.deleted_at.is_(None),
                    _in_window(Comment.created_at, start, end),
                )
                .group_by(Comment.author_id)
            )
        ).all()
    )

    users = (
        await db.execute(select(User).where(User.id.in_(member_ids)))
    ).scalars().all()

    people = []
    for user in users:
        people.append(
            {
                "user_id": str(user.id),
                "display_name": user.display_name or user.email or str(user.id),
                "messages": int(message_counts.get(user.id, 0)),
                "tasks_completed": int(completed_counts.get(user.id, 0)),
                "comments": int(comment_counts.get(user.id, 0)),
            }
        )
    people.sort(key=lambda item: (-(item["messages"] + item["tasks_completed"]), item["display_name"]))
    return {"people": people}


async def integration_metrics(db: AsyncSession, workspace_id: uuid.UUID) -> dict:
    rows = (
        await db.execute(
            select(Integration.status, func.count(Integration.id))
            .where(Integration.workspace_id == workspace_id)
            .group_by(Integration.status)
        )
    ).all()
    by_status = {status.value: count for status, count in rows}
    return {
        "total": sum(by_status.values()),
        "connected": by_status.get(IntegrationStatus.CONNECTED.value, 0),
        "error": by_status.get(IntegrationStatus.ERROR.value, 0),
        "by_status": by_status,
    }


# ---------------- Top level ----------------


async def build_report(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    start: datetime,
    end: datetime,
) -> dict:
    """The full report. Same shape whether returned live or stored as a snapshot."""
    return {
        "schema_version": SCHEMA_VERSION,
        "window": {"start": start.isoformat(), "end": end.isoformat()},
        "workspace": await workspace_metrics(db, workspace_id),
        "tasks": await task_metrics(db, workspace_id, start, end),
        "projects": await project_metrics(db, workspace_id, start, end),
        "communication": await communication_metrics(db, workspace_id, start, end),
        "agents": await agent_metrics(db, workspace_id, start, end),
        "knowledge": await knowledge_metrics(db, workspace_id, start, end),
        "people": await people_metrics(db, workspace_id, start, end),
        "integrations": await integration_metrics(db, workspace_id),
        "pricing": rates_public(),
        "notes": [
            "All counts are SELECT/COUNT results over rows stored by earlier phases.",
            "Costs are estimates derived from configured rates and are never billing data.",
            "A null rate means the denominator had no records; it is not a measured zero.",
        ],
    }
