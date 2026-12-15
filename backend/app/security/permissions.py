"""Workspace-level permission helpers. Only two roles exist: manager, member."""
from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import forbidden, not_found
from app.models.workspace import User, Workspace, WorkspaceMember, WorkspaceRole


async def get_membership(db: AsyncSession, workspace_id: uuid.UUID, user_id: uuid.UUID) -> WorkspaceMember | None:
    result = await db.execute(
        select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == user_id,
        )
    )
    return result.scalar_one_or_none()


async def get_active_workspace(db: AsyncSession, workspace_id: uuid.UUID) -> Workspace:
    result = await db.execute(
        select(Workspace).where(Workspace.id == workspace_id, Workspace.deleted_at.is_(None))
    )
    workspace = result.scalar_one_or_none()
    if workspace is None:
        raise not_found("Workspace not found")
    return workspace


async def require_membership(
    db: AsyncSession, workspace_id: uuid.UUID, user: User
) -> WorkspaceMember:
    """Enforce workspace isolation: non-members get 403, missing workspace 404."""
    await get_active_workspace(db, workspace_id)
    membership = await get_membership(db, workspace_id, user.id)
    if membership is None:
        raise forbidden("You are not a member of this workspace")
    return membership


async def require_manager(
    db: AsyncSession, workspace_id: uuid.UUID, user: User
) -> WorkspaceMember:
    membership = await require_membership(db, workspace_id, user)
    if membership.role != WorkspaceRole.MANAGER:
        raise forbidden("Only a Manager can perform this action")
    return membership


def is_manager(membership: WorkspaceMember) -> bool:
    return membership.role == WorkspaceRole.MANAGER
