"""Phase 9 API: automation rules, executions, approvals.

Managing rules and deciding approvals are Manager actions. Reading is open to
members. Approval decisions run the gated steps synchronously against the same
engine — the response is the resulting execution, so a caller sees exactly
what ran.
"""
import uuid

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db
from app.models.automation import ApprovalStatus, AutomationTrigger, ExecutionStatus
from app.models.workspace import User
from app.schemas.automation import (
    ApprovalDecision,
    ApprovalOut,
    AutomationCreate,
    AutomationOut,
    AutomationUpdate,
    ExecutionOut,
    ManualTriggerIn,
    catalog,
)
from app.security.identity import get_current_user
from app.services import automation_service as svc

router = APIRouter(tags=["automations"])


@router.get("/automations/catalog")
async def automation_catalog(current_user: User = Depends(get_current_user)):
    return catalog()


@router.get("/workspaces/{workspace_id}/automations", response_model=list[AutomationOut])
async def list_automations(
    workspace_id: uuid.UUID,
    trigger: AutomationTrigger | None = Query(default=None),
    enabled_only: bool = Query(default=False),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.list_automations(
        db, workspace_id, current_user, trigger=trigger, enabled_only=enabled_only
    )


@router.post(
    "/workspaces/{workspace_id}/automations",
    response_model=AutomationOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_automation(
    workspace_id: uuid.UUID,
    payload: AutomationCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.create_automation(
        db,
        workspace_id,
        current_user,
        name=payload.name,
        description=payload.description,
        trigger=payload.trigger,
        condition=payload.condition,
        actions=payload.actions,
        is_enabled=payload.is_enabled,
        requires_approval=payload.requires_approval,
        max_retries=payload.max_retries,
        schedule_config=payload.schedule_config,
    )


@router.get("/workspaces/{workspace_id}/automations/status")
async def automation_status(
    workspace_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.automation_status(db, workspace_id, current_user)


# Literal segments must be registered before /{automation_id} routes, or
# FastAPI parses "executions"/"approvals" as an automation id.
@router.get(
    "/workspaces/{workspace_id}/automations/executions",
    response_model=list[ExecutionOut],
)
async def list_executions(
    workspace_id: uuid.UUID,
    response: Response,
    automation_id: uuid.UUID | None = Query(default=None),
    exec_status: ExecutionStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    rows, total = await svc.list_executions(
        db, workspace_id, current_user,
        automation_id=automation_id, status=exec_status, limit=limit,
    )
    response.headers["X-Total-Count"] = str(total)
    return rows


@router.get(
    "/workspaces/{workspace_id}/automations/executions/{execution_id}",
    response_model=ExecutionOut,
)
async def get_execution(
    workspace_id: uuid.UUID,
    execution_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.get_execution(db, workspace_id, current_user, execution_id)


@router.post(
    "/workspaces/{workspace_id}/automations/executions/{execution_id}/decide",
    response_model=ExecutionOut,
)
async def decide_approval(
    workspace_id: uuid.UUID,
    execution_id: uuid.UUID,
    payload: ApprovalDecision,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.decide(
        db, workspace_id, current_user, execution_id,
        approve=payload.approve, note=payload.note,
    )


@router.get(
    "/workspaces/{workspace_id}/automations/approvals",
    response_model=list[ApprovalOut],
)
async def list_approvals(
    workspace_id: uuid.UUID,
    approval_status: ApprovalStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await svc.expire_stale_approvals(db, workspace_id)
    return await svc.list_approvals(
        db, workspace_id, current_user, status=approval_status, limit=limit
    )


@router.get("/workspaces/{workspace_id}/automations/{automation_id}", response_model=AutomationOut)
async def get_automation(
    workspace_id: uuid.UUID,
    automation_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.get_automation(db, workspace_id, current_user, automation_id)


@router.patch("/workspaces/{workspace_id}/automations/{automation_id}", response_model=AutomationOut)
async def update_automation(
    workspace_id: uuid.UUID,
    automation_id: uuid.UUID,
    payload: AutomationUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.update_automation(
        db,
        workspace_id,
        current_user,
        automation_id,
        **payload.model_dump(exclude_unset=True),
    )


@router.delete(
    "/workspaces/{workspace_id}/automations/{automation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_automation(
    workspace_id: uuid.UUID,
    automation_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await svc.delete_automation(db, workspace_id, current_user, automation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/workspaces/{workspace_id}/automations/{automation_id}/trigger",
    response_model=ExecutionOut,
    status_code=status.HTTP_201_CREATED,
)
async def trigger_automation(
    workspace_id: uuid.UUID,
    automation_id: uuid.UUID,
    payload: ManualTriggerIn | None = None,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.trigger_manual(
        db, workspace_id, current_user, automation_id,
        event=(payload.event if payload else {}),
    )
