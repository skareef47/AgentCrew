"""Workspace business logic (Phase 2)."""
from __future__ import annotations

import secrets
import uuid

from sqlalchemy import select
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import bad_request, conflict, not_found
from app.database.base import utcnow
from app.models.workspace import (
    User,
    Workspace,
    WorkspaceActivity,
    WorkspaceInvitation,
    WorkspaceMember,
    WorkspaceRole,
)
from app.schemas.workspace import WorkspaceCreate, WorkspaceUpdate, slugify
from app.security.permissions import get_membership, require_manager, require_membership


async def record_activity(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    actor_id: uuid.UUID,
    action: str,
    target_type: str = "",
    target_id: str = "",
) -> None:
    db.add(
        WorkspaceActivity(
            workspace_id=workspace_id,
            actor_id=actor_id,
            action=action,
            target_type=target_type,
            target_id=str(target_id),
        )
    )


async def _unique_slug(db: AsyncSession, base: str) -> str:
    slug = base
    suffix = 1
    while True:
        result = await db.execute(select(Workspace).where(Workspace.slug == slug))
        if result.scalar_one_or_none() is None:
            return slug
        suffix += 1
        slug = f"{base}-{suffix}"


async def create_workspace(db: AsyncSession, owner: User, payload: WorkspaceCreate) -> Workspace:
    base_slug = payload.slug or slugify(payload.name)
    slug = await _unique_slug(db, base_slug)
    workspace = Workspace(
        name=payload.name,
        slug=slug,
        description=payload.description,
        settings={},
        owner_id=owner.id,
    )
    db.add(workspace)
    await db.flush()
    db.add(
        WorkspaceMember(
            workspace_id=workspace.id,
            user_id=owner.id,
            role=WorkspaceRole.MANAGER,
            preferences={},
        )
    )
    await record_activity(db, workspace.id, owner.id, "workspace.created", "workspace", workspace.id)
    await db.commit()
    await db.refresh(workspace)
    return workspace


async def list_user_workspaces(db: AsyncSession, user: User) -> list[Workspace]:
    result = await db.execute(
        select(Workspace)
        .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
        .where(WorkspaceMember.user_id == user.id, Workspace.deleted_at.is_(None))
        .order_by(Workspace.created_at.desc())
    )
    return list(result.scalars().unique().all())


async def get_workspace_for_member(
    db: AsyncSession, workspace_id: uuid.UUID, user: User
) -> tuple[Workspace, WorkspaceMember]:
    membership = await require_membership(db, workspace_id, user)
    result = await db.execute(
        select(Workspace).where(Workspace.id == workspace_id, Workspace.deleted_at.is_(None))
    )
    workspace = result.scalar_one()
    return workspace, membership


async def update_workspace(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, payload: WorkspaceUpdate
) -> Workspace:
    await require_manager(db, workspace_id, user)
    result = await db.execute(select(Workspace).where(Workspace.id == workspace_id))
    workspace = result.scalar_one()
    if payload.name is not None:
        workspace.name = payload.name
    if payload.description is not None:
        workspace.description = payload.description
    if payload.settings is not None:
        merged = dict(workspace.settings or {})
        merged.update(payload.settings)
        workspace.settings = merged
    await record_activity(db, workspace_id, user.id, "workspace.updated", "workspace", workspace_id)
    await db.commit()
    await db.refresh(workspace)
    return workspace


async def delete_workspace(db: AsyncSession, workspace_id: uuid.UUID, user: User) -> None:
    """Soft delete: row is kept with deleted_at; member access ends immediately."""
    await require_manager(db, workspace_id, user)
    result = await db.execute(select(Workspace).where(Workspace.id == workspace_id))
    workspace = result.scalar_one()
    workspace.deleted_at = utcnow()
    await record_activity(db, workspace_id, user.id, "workspace.deleted", "workspace", workspace_id)
    await db.commit()


async def list_members(db: AsyncSession, workspace_id: uuid.UUID, user: User) -> list[WorkspaceMember]:
    await require_membership(db, workspace_id, user)
    result = await db.execute(
        select(WorkspaceMember)
        .options(selectinload(WorkspaceMember.user))
        .where(WorkspaceMember.workspace_id == workspace_id)
        .order_by(WorkspaceMember.created_at.asc())
    )
    return list(result.scalars().all())


async def add_member_directly(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    actor: User,
    target_user_id: uuid.UUID,
    role: WorkspaceRole,
) -> WorkspaceMember:
    await require_manager(db, workspace_id, actor)
    existing = await get_membership(db, workspace_id, target_user_id)
    if existing is not None:
        raise conflict("User is already a member of this workspace")
    member = WorkspaceMember(
        workspace_id=workspace_id, user_id=target_user_id, role=role, preferences={}
    )
    db.add(member)
    await record_activity(db, workspace_id, actor.id, "member.added", "member", member.id)
    await db.commit()
    await db.refresh(member)
    return member


async def update_member_role(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    actor: User,
    member_id: uuid.UUID,
    role: WorkspaceRole,
) -> WorkspaceMember:
    await require_manager(db, workspace_id, actor)
    result = await db.execute(
        select(WorkspaceMember)
        .options(selectinload(WorkspaceMember.user))
        .where(
            WorkspaceMember.id == member_id, WorkspaceMember.workspace_id == workspace_id
        )
    )
    member = result.scalar_one_or_none()
    if member is None:
        raise not_found("Member not found in this workspace")
    member.role = role
    await record_activity(db, workspace_id, actor.id, "member.role_changed", "member", member.id)
    await db.commit()
    await db.refresh(member)
    return member


async def remove_member(
    db: AsyncSession, workspace_id: uuid.UUID, actor: User, member_id: uuid.UUID
) -> None:
    await require_manager(db, workspace_id, actor)
    result = await db.execute(
        select(WorkspaceMember).where(
            WorkspaceMember.id == member_id, WorkspaceMember.workspace_id == workspace_id
        )
    )
    member = result.scalar_one_or_none()
    if member is None:
        raise not_found("Member not found in this workspace")
    if member.user_id == actor.id:
        raise bad_request("You cannot remove yourself. Ask another Manager.")
    target_user_id = member.user_id
    await db.delete(member)
    await record_activity(db, workspace_id, actor.id, "member.removed", "member", target_user_id)
    await db.commit()


async def update_member_preferences(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, preferences: dict
) -> WorkspaceMember:
    membership = await require_membership(db, workspace_id, user)
    merged = dict(membership.preferences or {})
    merged.update(preferences)
    membership.preferences = merged
    await db.commit()
    await db.refresh(membership)
    return membership


async def create_invitation(
    db: AsyncSession, workspace_id: uuid.UUID, actor: User, email: str, role: WorkspaceRole
) -> WorkspaceInvitation:
    await require_manager(db, workspace_id, actor)
    invitation = WorkspaceInvitation(
        workspace_id=workspace_id,
        email=email.lower(),
        role=role,
        token=secrets.token_urlsafe(32),
        invited_by_id=actor.id,
    )
    db.add(invitation)
    await record_activity(db, workspace_id, actor.id, "member.invited", "invitation", invitation.id)
    await db.commit()
    await db.refresh(invitation)
    return invitation


async def create_link_invitation(
    db: AsyncSession, workspace_id: uuid.UUID, actor: User
) -> WorkspaceInvitation:
    """Manager-only: create an anyone-with-the-link invitation (Member role).

    The invite accepts whoever completes email-code sign-in holding this
    token; the email column stores the sentinel "link" because no specific
    address is invited. Single-use: accept_invitation marks it accepted.
    """
    await require_manager(db, workspace_id, actor)
    # One live link per workspace: revoke previous unconsumed link invites so
    # a stale link stops working the moment a new one is generated.
    result = await db.execute(
        select(WorkspaceInvitation).where(
            WorkspaceInvitation.workspace_id == workspace_id,
            WorkspaceInvitation.email == "link",
            WorkspaceInvitation.accepted_at.is_(None),
            WorkspaceInvitation.revoked_at.is_(None),
        )
    )
    for old in result.scalars().all():
        old.revoked_at = utcnow()

    invitation = WorkspaceInvitation(
        workspace_id=workspace_id,
        email="link",
        role=WorkspaceRole.MEMBER,
        token=secrets.token_urlsafe(32),
        invited_by_id=actor.id,
    )
    db.add(invitation)
    await record_activity(db, workspace_id, actor.id, "member.invite_link_created", "invitation", invitation.id)
    await db.commit()
    await db.refresh(invitation)
    return invitation


async def list_invitations(
    db: AsyncSession, workspace_id: uuid.UUID, user: User
) -> list[WorkspaceInvitation]:
    await require_membership(db, workspace_id, user)
    result = await db.execute(
        select(WorkspaceInvitation)
        .where(WorkspaceInvitation.workspace_id == workspace_id)
        .order_by(WorkspaceInvitation.created_at.desc())
    )
    return list(result.scalars().all())


async def revoke_invitation(
    db: AsyncSession, workspace_id: uuid.UUID, actor: User, invitation_id: uuid.UUID
) -> WorkspaceInvitation:
    await require_manager(db, workspace_id, actor)
    result = await db.execute(
        select(WorkspaceInvitation).where(
            WorkspaceInvitation.id == invitation_id,
            WorkspaceInvitation.workspace_id == workspace_id,
        )
    )
    invitation = result.scalar_one_or_none()
    if invitation is None:
        raise not_found("Invitation not found in this workspace")
    invitation.revoked_at = utcnow()
    await record_activity(db, workspace_id, actor.id, "member.invitation_revoked", "invitation", invitation.id)
    await db.commit()
    await db.refresh(invitation)
    return invitation


async def accept_invitation(
    db: AsyncSession, user: User, token: str
) -> tuple[Workspace, WorkspaceMember]:
    result = await db.execute(
        select(WorkspaceInvitation).where(WorkspaceInvitation.token == token)
    )
    invitation = result.scalar_one_or_none()
    if invitation is None or invitation.revoked_at is not None or invitation.accepted_at is not None:
        raise not_found("Invitation is invalid, revoked, or already accepted")
    workspace_result = await db.execute(
        select(Workspace).where(
            Workspace.id == invitation.workspace_id, Workspace.deleted_at.is_(None)
        )
    )
    workspace = workspace_result.scalar_one_or_none()
    if workspace is None:
        raise not_found("Workspace not found")

    membership = await get_membership(db, invitation.workspace_id, user.id)
    if membership is None:
        membership = WorkspaceMember(
            workspace_id=invitation.workspace_id,
            user_id=user.id,
            role=invitation.role,
            preferences={},
        )
        db.add(membership)
        await db.flush()
    invitation.accepted_at = utcnow()
    await record_activity(db, invitation.workspace_id, user.id, "member.invitation_accepted", "member", membership.id)
    await db.commit()
    await db.refresh(membership)
    await db.refresh(workspace)
    return workspace, membership


async def list_activity(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, limit: int = 50, offset: int = 0
) -> list[WorkspaceActivity]:
    # The audit log is Manager-only: it shows what everyone did, including
    # members and their runs, which a Member should not read.
    await require_manager(db, workspace_id, user)
    result = await db.execute(
        select(WorkspaceActivity)
        .where(WorkspaceActivity.workspace_id == workspace_id)
        .order_by(WorkspaceActivity.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(result.scalars().all())
