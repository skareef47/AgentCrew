"""Automation event bus and loop prevention (Phase 9).

Domain services call `publish()` after their own transaction has committed.
Publishing only *queues* work: it creates the execution row(s) and schedules
the engine. Automation failures therefore never break the operation that
triggered them, which is exactly how the Phase 5 router already behaves.

Loop prevention — three independent layers, each observable:
  1. Depth cap: a causal chain of automation-caused executions may not exceed
     `AUTOMATION_MAX_DEPTH`. The execution that would exceed it is recorded as
     BLOCKED_LOOP and its actions never run.
  2. System-event quota: the dispatcher counts executions caused by automation
     actors in a trailing window and suppresses matching beyond the quota.
  3. Self-origin filter: service calls made by an automation system user are
     tagged, so their events carry `depth + 1` instead of looking human.

Events carry identifiers and enum values only — never message bodies, prompts,
or credentials.
"""
from __future__ import annotations

import logging
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.database.base import utcnow
from app.models.automation import Automation, AutomationExecution, AutomationTrigger, ExecutionStatus
from app.models.workspace import User
from app.security.permissions import get_membership

log = logging.getLogger(__name__)


def automation_system_user_id(workspace_id: uuid.UUID) -> str:
    """Stable external_id for a workspace's automation system user."""
    return f"automation:{workspace_id}"


async def ensure_automation_user(db: AsyncSession, workspace_id) -> User:
    """Get or create the internal user automations act as.

    The user IS a workspace member (role `member`), because the domain
    services re-check membership on every call and an automation must be able
    to post a message or create a task in its own workspace. It can never act
    outside that workspace: every handler passes the execution's workspace_id
    and the service layer filters by it. Authorship stays distinguishable
    because the external_id is `automation:{workspace_id}`.
    """
    from app.models.workspace import WorkspaceMember, WorkspaceRole

    external_id = automation_system_user_id(workspace_id)
    user = (
        await db.execute(select(User).where(User.external_id == external_id))
    ).scalar_one_or_none()
    if user is None:
        user = User(external_id=external_id, email=None, display_name="Automation")
        db.add(user)
        await db.flush()

    membership = await get_membership(db, workspace_id, user.id)
    if membership is None:
        db.add(
            WorkspaceMember(
                workspace_id=workspace_id,
                user_id=user.id,
                role=WorkspaceRole.MEMBER,
                preferences={},
            )
        )
        await db.flush()
    return user


def is_automation_user(user: User | None) -> bool:
    return bool(user and (user.external_id or "").startswith("automation:"))


async def _open_executions(db: AsyncSession, workspace_id: uuid.UUID) -> int:
    return int(
        (
            await db.execute(
                select(func.count(AutomationExecution.id)).where(
                    AutomationExecution.workspace_id == workspace_id,
                    AutomationExecution.status.in_(
                        [ExecutionStatus.QUEUED, ExecutionStatus.RUNNING]
                    ),
                )
            )
        ).scalar_one()
        or 0
    )


async def publish(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    trigger: str,
    event: dict,
    *,
    actor_id: uuid.UUID | None = None,
    depth: int = 0,
    caused_by_execution_id: uuid.UUID | None = None,
) -> list[AutomationExecution]:
    """Queue executions for every enabled rule matching `trigger`.

    `depth` is the causal depth of the *source* event: 0 for a human action,
    1+ when an automation caused it. The engine rejects executions above the
    depth cap, so a rule that triggers itself terminates observably instead
    of recursing forever.
    """
    executions: list[AutomationExecution] = []
    try:
        from app.workers.dispatcher import enqueue_automation_execution

        rules = (
            await db.execute(
                select(Automation).where(
                    Automation.workspace_id == workspace_id,
                    Automation.trigger == AutomationTrigger(trigger),
                    Automation.is_enabled.is_(True),
                    Automation.deleted_at.is_(None),
                )
            )
        ).scalars().all()

        for rule in rules:
            execution = AutomationExecution(
                workspace_id=workspace_id,
                automation_id=rule.id,
                status=ExecutionStatus.QUEUED,
                trigger_event=trigger,
                event=event,
                depth=depth,
                caused_by_execution_id=caused_by_execution_id,
                executed_by_id=actor_id,
            )
            db.add(execution)
            executions.append(execution)
        await db.commit()

        for execution in executions:
            await enqueue_automation_execution(execution.id)
    except Exception:  # never let automation break the triggering operation
        log.exception("automation publish failed for %s", trigger)
        try:
            await db.rollback()
        except Exception:
            pass
    return executions


async def next_depth_for_actor(db: AsyncSession, actor: User | None) -> int:
    """Depth for events caused by this actor: automations increment the chain."""
    return 1 if is_automation_user(actor) else 0


_depth_context: dict = {}


def set_current_depth(depth: int) -> None:
    """Record the depth of the execution currently performing actions."""
    _depth_context["depth"] = depth
    _depth_context["execution_id"] = None


def set_current_execution(execution_id, depth: int) -> None:
    _depth_context["execution_id"] = str(execution_id) if execution_id else None
    _depth_context["depth"] = depth


def current_depth() -> int:
    """Depth stamped onto events published during an automation action."""
    return int(_depth_context.get("depth") or 0)


def current_execution_id() -> uuid.UUID | None:
    value = _depth_context.get("execution_id")
    return uuid.UUID(value) if value else None


def clear_current() -> None:
    _depth_context.clear()


async def chain_depth_exceeded(db: AsyncSession, workspace_id: uuid.UUID, depth: int) -> bool:
    return depth > get_settings().automation_max_depth


async def system_event_quota_exceeded(
    db: AsyncSession, workspace_id: uuid.UUID, *, within_seconds: int | None = None
) -> bool:
    """True when automation-caused executions in the window hit the quota."""
    from datetime import timedelta

    settings = get_settings()
    window = within_seconds or settings.automation_loop_window_seconds
    since = utcnow() - timedelta(seconds=window)
    count = int(
        (
            await db.execute(
                select(func.count(AutomationExecution.id)).where(
                    AutomationExecution.workspace_id == workspace_id,
                    AutomationExecution.depth > 0,
                    AutomationExecution.created_at >= since,
                )
            )
        ).scalar_one()
        or 0
    )
    return count >= settings.automation_max_system_events_per_window


async def actor_for_execution(
    db: AsyncSession, execution: AutomationExecution
) -> User | None:
    """Resolve who actions run as.

    A human-triggered execution acts as that human (already authorised by the
    service layer when the event was produced). An automation-caused or
    scheduled execution acts as the automation system user, which is scoped to
    its own narrow action handlers and can never read another workspace.
    """
    if execution.depth == 0 and execution.executed_by_id:
        user = (
            await db.execute(select(User).where(User.id == execution.executed_by_id))
        ).scalar_one_or_none()
        if user is not None:
            return user
    return await ensure_automation_user(db, execution.workspace_id)


async def human_actor_is_member(
    db: AsyncSession, workspace_id: uuid.UUID, user: User | None
) -> bool:
    """Re-check authorisation at execution time (membership can change)."""
    if user is None or is_automation_user(user):
        return True  # scoped system actor; handlers enforce workspace scope
    return await get_membership(db, workspace_id, user.id) is not None
