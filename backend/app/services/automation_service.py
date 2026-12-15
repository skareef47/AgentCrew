"""Phase 9 business logic: automation rules, executions, approvals.

Authorisation:
  * Creating, editing, enabling/disabling, deleting rules: Manager only.
  * Manual runs and approval decisions: Manager only.
  * Reading rules, executions and approvals: any workspace member.

Nothing here executes an action. Execution is the engine's job, reached only
through the durable queue (or the inline dispatcher in dev/tests).
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.automation import actions as action_mod
from app.automation import conditions
from app.automation.engine import decide_approval
from app.core.config import get_settings
from app.core.errors import forbidden
from app.database.base import utcnow
from app.models.automation import (
    ApprovalStatus,
    Automation,
    AutomationApproval,
    AutomationExecution,
    AutomationTrigger,
    ExecutionStatus,
)
from app.models.workspace import User
from app.security.permissions import require_manager, require_membership
from app.services.workspace_service import record_activity


async def _get_automation(
    db: AsyncSession, workspace_id: uuid.UUID, automation_id: uuid.UUID
) -> Automation:
    row = (
        await db.execute(
            select(Automation).where(
                Automation.id == automation_id,
                Automation.workspace_id == workspace_id,
                Automation.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        from app.core.errors import not_found

        raise not_found("Automation not found in this workspace")
    return row


def _validate_rule(trigger: AutomationTrigger, condition: dict, actions: list) -> None:
    from app.core.errors import bad_request

    try:
        conditions.validate_condition(condition or {})
    except conditions.ConditionError as exc:
        raise bad_request(f"Invalid condition: {exc}") from exc
    action_mod.validate_actions(actions)


async def create_automation(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    *,
    name: str,
    description: str = "",
    trigger: AutomationTrigger,
    condition: dict | None = None,
    actions: list | None = None,
    is_enabled: bool = True,
    requires_approval: bool = False,
    max_retries: int | None = None,
    schedule_config: dict | None = None,
) -> Automation:
    await require_manager(db, workspace_id, user)
    _validate_rule(trigger, condition or {}, actions or [])
    rule = Automation(
        workspace_id=workspace_id,
        name=name[:200],
        description=(description or "")[:1000],
        trigger=trigger,
        condition=condition or {},
        actions=actions or [],
        is_enabled=is_enabled,
        requires_approval=requires_approval,
        max_retries=(
            get_settings().automation_default_max_retries
            if max_retries is None
            else max(0, min(int(max_retries), 10))
        ),
        schedule_config=schedule_config or {},
        created_by_id=user.id,
    )
    db.add(rule)
    await db.flush()
    await record_activity(db, workspace_id, user.id, "automation.created", "automation", rule.id)
    await db.commit()
    await db.refresh(rule)
    return rule


async def list_automations(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    *,
    trigger: AutomationTrigger | None = None,
    enabled_only: bool = False,
) -> list[Automation]:
    await require_membership(db, workspace_id, user)
    stmt = select(Automation).where(
        Automation.workspace_id == workspace_id, Automation.deleted_at.is_(None)
    )
    if trigger is not None:
        stmt = stmt.where(Automation.trigger == trigger)
    if enabled_only:
        stmt = stmt.where(Automation.is_enabled.is_(True))
    stmt = stmt.order_by(Automation.created_at.desc())
    return list((await db.execute(stmt)).scalars().all())


async def get_automation(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, automation_id: uuid.UUID
) -> Automation:
    await require_membership(db, workspace_id, user)
    return await _get_automation(db, workspace_id, automation_id)


async def update_automation(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    automation_id: uuid.UUID,
    *,
    name: str | None = None,
    description: str | None = None,
    trigger: AutomationTrigger | None = None,
    condition: dict | None = None,
    actions: list | None = None,
    is_enabled: bool | None = None,
    requires_approval: bool | None = None,
    max_retries: int | None = None,
    schedule_config: dict | None = None,
) -> Automation:
    await require_manager(db, workspace_id, user)
    rule = await _get_automation(db, workspace_id, automation_id)
    if condition is not None or actions is not None or trigger is not None:
        _validate_rule(
            trigger or rule.trigger, condition if condition is not None else rule.condition,
            actions if actions is not None else rule.actions,
        )
    if name is not None:
        rule.name = name[:200]
    if description is not None:
        rule.description = description[:1000]
    if trigger is not None:
        rule.trigger = trigger
    if condition is not None:
        rule.condition = condition
    if actions is not None:
        rule.actions = actions
    if is_enabled is not None:
        rule.is_enabled = is_enabled
    if requires_approval is not None:
        rule.requires_approval = requires_approval
    if max_retries is not None:
        rule.max_retries = max(0, min(int(max_retries), 10))
    if schedule_config is not None:
        rule.schedule_config = schedule_config
    await db.commit()
    await db.refresh(rule)
    return rule


async def delete_automation(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, automation_id: uuid.UUID
) -> None:
    await require_manager(db, workspace_id, user)
    rule = await _get_automation(db, workspace_id, automation_id)
    rule.deleted_at = utcnow()
    await record_activity(db, workspace_id, user.id, "automation.deleted", "automation", rule.id)
    await db.commit()


async def trigger_manual(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, automation_id: uuid.UUID, event: dict | None = None
) -> AutomationExecution:
    """Manager-initiated run with an optional hand-supplied event payload."""
    await require_manager(db, workspace_id, user)
    rule = await _get_automation(db, workspace_id, automation_id)
    execution = AutomationExecution(
        workspace_id=workspace_id,
        automation_id=rule.id,
        status=ExecutionStatus.QUEUED,
        trigger_event=AutomationTrigger.MANUAL.value,
        event=event or {},
        depth=0,
        executed_by_id=user.id,
    )
    db.add(execution)
    await db.flush()
    await record_activity(
        db, workspace_id, user.id, "automation.triggered", "automation_execution", execution.id
    )
    await db.commit()
    await db.refresh(execution)

    from app.workers.dispatcher import enqueue_automation_execution

    await enqueue_automation_execution(execution.id)
    return execution


# ---------------- Executions / approvals ----------------


async def list_executions(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    *,
    automation_id: uuid.UUID | None = None,
    status: ExecutionStatus | None = None,
    limit: int = 50,
) -> tuple[list[AutomationExecution], int]:
    await require_membership(db, workspace_id, user)
    stmt = select(AutomationExecution).where(
        AutomationExecution.workspace_id == workspace_id
    )
    count_stmt = select(func.count(AutomationExecution.id)).where(
        AutomationExecution.workspace_id == workspace_id
    )
    if automation_id is not None:
        stmt = stmt.where(AutomationExecution.automation_id == automation_id)
        count_stmt = count_stmt.where(AutomationExecution.automation_id == automation_id)
    if status is not None:
        stmt = stmt.where(AutomationExecution.status == status)
        count_stmt = count_stmt.where(AutomationExecution.status == status)
    total = (await db.execute(count_stmt)).scalar_one()
    stmt = stmt.order_by(AutomationExecution.created_at.desc()).limit(limit)
    return list((await db.execute(stmt)).scalars().all()), int(total or 0)


async def get_execution(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, execution_id: uuid.UUID
) -> AutomationExecution:
    await require_membership(db, workspace_id, user)
    row = (
        await db.execute(
            select(AutomationExecution).where(
                AutomationExecution.id == execution_id,
                AutomationExecution.workspace_id == workspace_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        from app.core.errors import not_found

        raise not_found("Execution not found in this workspace")
    return row


async def list_approvals(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    *,
    status: ApprovalStatus | None = None,
    limit: int = 50,
) -> list[AutomationApproval]:
    await require_membership(db, workspace_id, user)
    stmt = select(AutomationApproval).where(
        AutomationApproval.workspace_id == workspace_id
    )
    if status is not None:
        stmt = stmt.where(AutomationApproval.status == status)
    stmt = stmt.order_by(AutomationApproval.created_at.desc()).limit(limit)
    return list((await db.execute(stmt)).scalars().all())


async def expire_stale_approvals(db: AsyncSession, workspace_id: uuid.UUID) -> int:
    """Mark overdue pending approvals EXPIRED so they cannot be decided later."""
    now = datetime.now(tz=utcnow().tzinfo)
    rows = (
        await db.execute(
            select(AutomationApproval).where(
                AutomationApproval.workspace_id == workspace_id,
                AutomationApproval.status == ApprovalStatus.PENDING,
                AutomationApproval.expires_at.is_not(None),
                AutomationApproval.expires_at <= now,
            )
        )
    ).scalars().all()
    for row in rows:
        row.status = ApprovalStatus.EXPIRED
        row.decided_at = utcnow()
        execution = (
            await db.execute(
                select(AutomationExecution).where(
                    AutomationExecution.id == row.execution_id
                )
            )
        ).scalar_one_or_none()
        if execution is not None and execution.status == ExecutionStatus.AWAITING_APPROVAL:
            execution.status = ExecutionStatus.REJECTED
            execution.error = "Approval expired without a decision; actions were not run."
            execution.finished_at = utcnow()
            for record in execution.steps or []:
                if record.get("status") == "awaiting_approval":
                    record["status"] = "rejected"
    if rows:
        await db.commit()
    return len(rows)


async def decide(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    execution_id: uuid.UUID,
    *,
    approve: bool,
    note: str = "",
) -> AutomationExecution:
    """Decide the pending approval for an execution (Manager only)."""
    await expire_stale_approvals(db, workspace_id)
    return await decide_approval(
        db, workspace_id, execution_id, decider=user, approve=approve, note=note
    )


async def automation_status(db: AsyncSession, workspace_id: uuid.UUID, user: User) -> dict:
    await require_membership(db, workspace_id, user)
    settings = get_settings()
    rules_total = int(
        (
            await db.execute(
                select(func.count(Automation.id)).where(
                    Automation.workspace_id == workspace_id, Automation.deleted_at.is_(None)
                )
            )
        ).scalar_one()
        or 0
    )
    rules_enabled = int(
        (
            await db.execute(
                select(func.count(Automation.id)).where(
                    Automation.workspace_id == workspace_id,
                    Automation.deleted_at.is_(None),
                    Automation.is_enabled.is_(True),
                )
            )
        ).scalar_one()
        or 0
    )
    pending = int(
        (
            await db.execute(
                select(func.count(AutomationApproval.id)).where(
                    AutomationApproval.workspace_id == workspace_id,
                    AutomationApproval.status == ApprovalStatus.PENDING,
                )
            )
        ).scalar_one()
        or 0
    )
    blocked = int(
        (
            await db.execute(
                select(func.count(AutomationExecution.id)).where(
                    AutomationExecution.workspace_id == workspace_id,
                    AutomationExecution.status == ExecutionStatus.BLOCKED_LOOP,
                )
            )
        ).scalar_one()
        or 0
    )
    failed = int(
        (
            await db.execute(
                select(func.count(AutomationExecution.id)).where(
                    AutomationExecution.workspace_id == workspace_id,
                    AutomationExecution.status == ExecutionStatus.FAILED,
                )
            )
        ).scalar_one()
        or 0
    )
    return {
        "rules": {"total": rules_total, "enabled": rules_enabled},
        "pending_approvals": pending,
        "blocked_loop_executions": blocked,
        "failed_executions": failed,
        "limits": {
            "max_depth": settings.automation_max_depth,
            "max_system_events_per_window": settings.automation_max_system_events_per_window,
            "loop_window_seconds": settings.automation_loop_window_seconds,
            "default_max_retries": settings.automation_default_max_retries,
            "approval_ttl_seconds": settings.automation_approval_ttl_seconds,
        },
        "known_triggers": [trigger.value for trigger in AutomationTrigger],
        "known_actions": action_mod.known_action_types(),
        "notes": [
            "Executions are durable rows; inline and ARQ modes run the same engine.",
            "Loops are stopped by depth cap and system-event quota, and recorded as blocked_loop.",
            "Approval-gated steps never run until a Manager decides.",
        ],
    }
