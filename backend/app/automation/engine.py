"""Automation engine (Phase 9).

One execution = one rule firing for one event. The engine:

  1. Enforces loop prevention BEFORE any condition or action runs.
  2. Evaluates the rule's condition safely (closed operator set).
  3. Stops for approval before the first side-effecting step that needs it,
     recording an AutomationApproval a Manager must decide.
  4. Runs steps in order. A failed step may retry up to the rule's budget;
     after that the execution is FAILED with the real error — and the steps
     that already ran are reported, not hidden.

Approvals resume the same execution row: `approve_execution` flips
AWAITING_APPROVAL back to RUNNING and re-enters the engine at the approved
step, so history stays on one durable record.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.automation import actions as action_mod
from app.automation import conditions, events as event_mod
from app.core.config import get_settings
from app.core.errors import bad_request, not_found
from app.database.base import utcnow
from app.models.automation import (
    ApprovalStatus,
    Automation,
    AutomationApproval,
    AutomationExecution,
    ExecutionStatus,
    StepStatus,
)

log = logging.getLogger(__name__)


def _now() -> datetime:
    return utcnow()


def _backoff_seconds(attempt: int) -> float:
    settings = get_settings()
    base = settings.automation_retry_backoff_seconds
    return min(base * (2 ** max(attempt - 1, 0)), 3600)


def _touch_steps(execution: AutomationExecution) -> list:
    """Return the steps list and mark it dirty.

    Mutating a JSON list in place is invisible to SQLAlchemy's change
    tracking, so every mutation must go through flag_modified or the row
    keeps showing the previous `pending` state.
    """
    steps = list(execution.steps or [])
    execution.steps = steps
    flag_modified(execution, "steps")
    return steps


async def _load_execution(db: AsyncSession, execution_id: uuid.UUID) -> AutomationExecution:
    row = (
        await db.execute(
            select(AutomationExecution).where(AutomationExecution.id == execution_id)
        )
    ).scalar_one_or_none()
    if row is None:
        raise not_found("Automation execution not found")
    return row


async def _load_automation(db: AsyncSession, automation_id: uuid.UUID) -> Automation:
    row = (
        await db.execute(select(Automation).where(Automation.id == automation_id))
    ).scalar_one_or_none()
    if row is None:
        raise not_found("Automation not found")
    return row


async def execute_automation(db: AsyncSession, execution_id: uuid.UUID, *, resume_from_step: int = 0) -> AutomationExecution:
    """Run (or resume) one execution. Safe to call from a worker or inline."""
    execution = await _load_execution(db, execution_id)
    automation = await _load_automation(db, execution.automation_id)

    # --- Loop prevention, layer 1: depth cap (before anything else) ---
    if execution.depth > get_settings().automation_max_depth:
        execution.status = ExecutionStatus.BLOCKED_LOOP
        execution.error = (
            f"Autonomous chain depth {execution.depth} exceeds the maximum "
            f"{get_settings().automation_max_depth}; actions were not run."
        )
        execution.finished_at = _now()
        await db.commit()
        await db.refresh(execution)
        return execution

    # --- Loop prevention, layer 2: system-event quota ---
    if execution.depth > 0 and await event_mod.system_event_quota_exceeded(
        db, execution.workspace_id
    ):
        execution.status = ExecutionStatus.BLOCKED_LOOP
        execution.error = (
            "Automation-caused executions in this workspace exceeded the "
            "per-window quota; this run was suppressed."
        )
        execution.finished_at = _now()
        await db.commit()
        await db.refresh(execution)
        return execution

    # --- Condition ---
    if resume_from_step == 0:
        ok, reason = conditions.evaluate(automation.condition or {}, execution.event or {})
        execution.condition_result = ok
        execution.condition_reason = reason[:500]
        if not ok:
            execution.status = ExecutionStatus.SKIPPED
            execution.finished_at = _now()
            automation.last_run_at = _now()
            await db.commit()
            await db.refresh(execution)
            return execution

    actor = await event_mod.actor_for_execution(db, execution)
    if not await event_mod.human_actor_is_member(db, execution.workspace_id, actor):
        execution.status = ExecutionStatus.FAILED
        execution.error = "The triggering user is no longer a workspace member; actions were not run."
        execution.finished_at = _now()
        await db.commit()
        await db.refresh(execution)
        return execution

    steps = _touch_steps(execution)
    actions = list(automation.actions or [])
    while len(steps) < len(actions):
        steps.append(
            {
                "step_index": len(steps),
                "type": actions[len(steps)].get("type", ""),
                "status": StepStatus.PENDING.value,
                "attempts": 0,
                "output": {},
                "error": "",
            }
        )
    execution.steps = steps
    flag_modified(execution, "steps")

    execution.status = ExecutionStatus.RUNNING
    execution.started_at = execution.started_at or _now()
    execution.executed_by_id = actor.id
    automation.last_run_at = _now()
    await db.commit()

    for index in range(resume_from_step, len(actions)):
        step = actions[index]
        record = execution.steps[index]

        # --- Approval gate ---
        if action_mod.step_needs_approval(step, automation):
            approved = await _approved_for_step(db, execution.id, index)
            if approved:
                pass  # a Manager already decided this exact step
            else:
                approval = await _pending_approval(db, execution.id, index)
                if approval is None:
                    approval = AutomationApproval(
                        workspace_id=execution.workspace_id,
                        execution_id=execution.id,
                        step_index=index,
                        status=ApprovalStatus.PENDING,
                        summary=action_mod.summarize(step, execution.event or "")[:1000],
                        requested_by_id=actor.id,
                        expires_at=_now()
                        + timedelta(seconds=get_settings().automation_approval_ttl_seconds),
                    )
                    db.add(approval)
                    await db.flush()
                record["status"] = StepStatus.AWAITING_APPROVAL.value
                flag_modified(execution, "steps")
                execution.status = ExecutionStatus.AWAITING_APPROVAL
                await db.commit()
                await db.refresh(execution)
                return execution

        # --- Run the step with retries ---
        # Stamp causal depth so any event this step causes is depth+1.
        event_mod.set_current_execution(execution.id, execution.depth + 1)
        record["status"] = StepStatus.RUNNING.value
        flag_modified(execution, "steps")
        await db.commit()

        attempts_allowed = max(1, (automation.max_retries or 0) + 1)
        last_error = ""
        # Capture plain values before the loop: a rollback expires ORM objects,
        # and touching expired attributes outside a greenlet crashes.
        execution_id = execution.id
        workspace_id = execution.workspace_id
        event_payload = dict(execution.event or {})
        for attempt in range(1, attempts_allowed + 1):
            if attempt > 1:
                # Previous attempt ended in rollback: reload expired state.
                await db.refresh(actor)
                await db.refresh(execution)
                record = execution.steps[index]
            record["attempts"] = attempt
            flag_modified(execution, "steps")
            try:
                output = await action_mod.execute_step(
                    db, actor, workspace_id, step, event_payload
                )
                record["status"] = StepStatus.SUCCEEDED.value
                record["output"] = output
                record["error"] = ""
                last_error = ""
                break
            except action_mod.ActionError as exc:
                last_error = str(exc)
                record["error"] = last_error[:2000]
            except Exception as exc:  # unexpected: still record the real cause
                last_error = f"{type(exc).__name__}: {exc}"
                record["error"] = last_error[:2000]

            if attempt < attempts_allowed:
                # Persist the attempt count before backing off, so a crash
                # mid-retry still shows how far the step got.
                await db.rollback()
                execution = await _load_execution(db, execution_id)
                record = execution.steps[index]
                record["status"] = StepStatus.RUNNING.value
                record["attempts"] = attempt
                record["error"] = last_error[:2000]
                flag_modified(execution, "steps")
                await db.commit()
                await asyncio.sleep(_backoff_seconds(attempt))
            else:
                # Final failure: clean the transaction, then stamp the record
                # in the block below.
                await db.rollback()
                execution = await _load_execution(db, execution_id)
                record = execution.steps[index]
                record["attempts"] = attempt
                record["error"] = last_error[:2000]
                flag_modified(execution, "steps")

        flag_modified(execution, "steps")
        await db.commit()

        if last_error:
            record["status"] = StepStatus.FAILED.value
            for later in execution.steps[index + 1:]:
                later["status"] = StepStatus.SKIPPED.value
            flag_modified(execution, "steps")
            execution.status = ExecutionStatus.FAILED
            execution.error = f"Step {index} ({step.get('type')}) failed: {last_error}"[:2000]
            execution.finished_at = _now()
            await db.commit()
            await db.refresh(execution)
            return execution

    execution.status = ExecutionStatus.SUCCEEDED
    execution.finished_at = _now()
    execution.error = ""
    flag_modified(execution, "steps")
    await db.commit()
    await db.refresh(execution)
    return execution


async def _pending_approval(
    db: AsyncSession, execution_id: uuid.UUID, step_index: int
) -> AutomationApproval | None:
    return (
        await db.execute(
            select(AutomationApproval).where(
                AutomationApproval.execution_id == execution_id,
                AutomationApproval.step_index == step_index,
                AutomationApproval.status == ApprovalStatus.PENDING,
            )
        )
    ).scalar_one_or_none()


async def _approved_for_step(
    db: AsyncSession, execution_id: uuid.UUID, step_index: int
) -> bool:
    """True when a Manager has already approved this exact step."""
    row = (
        await db.execute(
            select(AutomationApproval.id).where(
                AutomationApproval.execution_id == execution_id,
                AutomationApproval.step_index == step_index,
                AutomationApproval.status == ApprovalStatus.APPROVED,
            )
        )
    ).first()
    return row is not None


async def decide_approval(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    execution_id: uuid.UUID,
    *,
    decider,
    approve: bool,
    note: str = "",
) -> AutomationExecution:
    """Manager-only decision. Approval re-enters the engine at that step."""
    from app.security.permissions import require_manager

    await require_manager(db, workspace_id, decider)
    execution = (
        await db.execute(
            select(AutomationExecution).where(
                AutomationExecution.id == execution_id,
                AutomationExecution.workspace_id == workspace_id,
            )
        )
    ).scalar_one_or_none()
    if execution is None:
        raise not_found("Execution not found in this workspace")

    approval = (
        await db.execute(
            select(AutomationApproval).where(
                AutomationApproval.execution_id == execution_id,
                AutomationApproval.status == ApprovalStatus.PENDING,
            ).order_by(AutomationApproval.step_index.asc())
        )
    ).scalars().first()
    if approval is None:
        # Distinguish "already decided/expired" from "never had one" so the
        # caller learns why.
        expired = (
            await db.execute(
                select(AutomationApproval).where(
                    AutomationApproval.execution_id == execution_id,
                    AutomationApproval.status == ApprovalStatus.EXPIRED,
                ).order_by(AutomationApproval.step_index.asc())
            )
        ).scalars().first()
        if expired is not None:
            raise bad_request(
                "This approval has expired; the execution was rejected."
            )
        raise bad_request("This execution has no pending approval")

    if approval.expires_at is not None:
        expires = approval.expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        if expires <= _now():
            approval.status = ApprovalStatus.EXPIRED
            approval.decided_by_id = decider.id
            approval.decided_at = _now()
            approval.decision_note = "Approval expired before a decision was recorded."
            execution.status = ExecutionStatus.REJECTED
            execution.error = "Approval expired without a decision; actions were not run."
            execution.finished_at = _now()
            for record in execution.steps or []:
                if record.get("status") == StepStatus.AWAITING_APPROVAL.value:
                    record["status"] = StepStatus.REJECTED.value
            await db.commit()
            raise bad_request("This approval has expired; the execution was rejected.")

    approval.status = ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED
    approval.decided_by_id = decider.id
    approval.decided_at = _now()
    approval.decision_note = (note or "")[:1000]

    steps = list(execution.steps or [])
    if not approve:
        for record in steps:
            if record.get("status") == StepStatus.AWAITING_APPROVAL.value:
                record["status"] = StepStatus.REJECTED.value
        execution.steps = steps
        execution.status = ExecutionStatus.REJECTED
        execution.error = "A Manager rejected this automation run."
        execution.finished_at = _now()
        await db.commit()
        await db.refresh(execution)
        return execution

    # Approved: mark the gated step ready and resume from it, skipping the gate
    # because the approval row now exists in APPROVED state.
    next_index = approval.step_index
    for record in steps:
        if record.get("status") == StepStatus.AWAITING_APPROVAL.value:
            record["status"] = StepStatus.PENDING.value
    execution.steps = steps
    execution.status = ExecutionStatus.RUNNING
    await db.commit()
    await db.refresh(execution)

    return await execute_automation(db, execution.id, resume_from_step=next_index)


async def dispatch_execution_async(execution_id: uuid.UUID) -> None:
    """Inline-mode entry point: fresh session, failures recorded, never stuck."""
    from app.database.session import get_session_factory

    factory = get_session_factory()
    try:
        async with factory() as db:
            await execute_automation(db, execution_id)
    except Exception as exc:
        log.exception("automation execution %s crashed", execution_id)
        try:
            async with factory() as db:
                execution = await _load_execution(db, execution_id)
                if execution.status in (ExecutionStatus.QUEUED, ExecutionStatus.RUNNING):
                    execution.status = ExecutionStatus.FAILED
                    execution.error = f"Engine error: {type(exc).__name__}: {exc}"[:2000]
                    execution.finished_at = _now()
                    await db.commit()
        except Exception:
            log.exception("could not record automation failure for %s", execution_id)
    finally:
        event_mod.clear_current()
