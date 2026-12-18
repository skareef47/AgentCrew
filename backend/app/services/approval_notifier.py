"""Deliver pending approvals to Managers' phones, exactly once.

The engine creates an AutomationApproval row when a risky step waits for a
decision. This module notices new pending rows and pushes each to every
Manager of the workspace, so the decision can be made from the mobile app.

Delivery state lives in the approval's `push_state` JSON column:
  {"attempts": n, "sent": true, "delivered": k, "last_error": "...", "at": iso}
A row is retried while nothing was delivered and attempts stay under the
configured cap; a delivered notice is never sent twice.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.database.base import utcnow
from app.models.automation import ApprovalStatus, AutomationApproval
from app.models.workspace import WorkspaceMember, WorkspaceRole
from app.services.push_service import send_push

log = logging.getLogger(__name__)


def _state(approval: AutomationApproval) -> dict:
    return dict(approval.push_state or {})


async def notify_approval(db: AsyncSession, approval: AutomationApproval) -> dict:
    """Push one pending approval to the workspace's Managers. Idempotent-ish."""
    settings = get_settings()
    state = _state(approval)
    if state.get("sent"):
        return {"status": "already_sent", "delivered": state.get("delivered", 0)}
    if approval.status != ApprovalStatus.PENDING:
        return {"status": "skipped", "reason": "approval is no longer pending"}
    if int(state.get("attempts") or 0) >= settings.push_max_attempts:
        return {"status": "skipped", "reason": "retry budget exhausted"}

    managers = list(
        (
            await db.execute(
                select(WorkspaceMember).where(
                    WorkspaceMember.workspace_id == approval.workspace_id,
                    WorkspaceMember.role == WorkspaceRole.MANAGER,
                )
            )
        ).scalars().all()
    )
    title = "Approval needed"
    body = approval.summary or "A risky step is waiting for your decision."
    delivered = 0
    reports = []
    for manager in managers:
        report = await send_push(
            db,
            approval.workspace_id,
            manager.user_id,
            title=title,
            body=body[:180],
            data={
                "kind": "approval",
                "approval_id": str(approval.id),
                "execution_id": str(approval.execution_id),
                "workspace_id": str(approval.workspace_id),
            },
        )
        reports.append(report)
        delivered += int(report.get("delivered") or 0)

    attempts = int(state.get("attempts") or 0) + 1
    errors = [e for r in reports for e in (r.get("errors") or [])]
    reasons = [r.get("reason") for r in reports if r.get("reason")]
    new_state = {
        "attempts": attempts,
        "sent": delivered > 0,
        "delivered": delivered,
        "last_error": "; ".join(errors)[:500],
        "last_skip": "; ".join(reasons)[:500],
        "at": utcnow().isoformat(),
    }
    approval.push_state = new_state
    await db.commit()
    return {"status": "sent" if delivered else "not_delivered", **new_state}


async def notify_pending_approvals(
    db: AsyncSession, *, since_minutes: int | None = None, workspace_id: uuid.UUID | None = None
) -> int:
    """Find pending approvals that still need a push and notify them."""
    settings = get_settings()
    stmt = select(AutomationApproval).where(
        AutomationApproval.status == ApprovalStatus.PENDING,
    )
    if since_minutes is not None:
        cutoff = utcnow() - timedelta(minutes=since_minutes)
        stmt = stmt.where(AutomationApproval.created_at >= cutoff)
    if workspace_id is not None:
        stmt = stmt.where(AutomationApproval.workspace_id == workspace_id)
    rows = list((await db.execute(stmt.order_by(AutomationApproval.created_at.asc()))).scalars().all())
    sent = 0
    for approval in rows:
        state = _state(approval)
        if state.get("sent") or int(state.get("attempts") or 0) >= settings.push_max_attempts:
            continue
        try:
            report = await notify_approval(db, approval)
            if report.get("sent"):
                sent += 1
        except Exception:
            log.exception("pushing approval %s failed", approval.id)
            try:
                await db.rollback()
            except Exception:
                pass
    return sent


async def push_loop() -> None:
    """Inline-mode poller: runs until cancelled (app shutdown)."""
    from app.database.session import get_session_factory

    poll = max(3, get_settings().push_poll_seconds)
    while True:
        try:
            factory = get_session_factory()
            async with factory() as db:
                # Only rows created recently: old undelivered notices are
                # stale decisions nobody can act on any more.
                await notify_pending_approvals(db, since_minutes=max(poll // 60 + 30, 60))
        except Exception:
            log.exception("approval push poll failed")
        await asyncio.sleep(poll)
