import uuid

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db
from app.models.workspace import User
from app.schemas.workspace import (
    ActivityOut,
    InvitationAccept,
    InvitationCreate,
    InvitationCreatedOut,
    InvitationOut,
    MemberOut,
    MemberPreferencesUpdate,
    MemberRoleUpdate,
    SwitchWorkspaceOut,
    WorkspaceCreate,
    WorkspaceOut,
    WorkspaceUpdate,
)
from app.security.identity import get_current_user
from app.services import workspace_service as svc

router = APIRouter(tags=["workspaces"])


@router.post("/workspaces", response_model=WorkspaceOut, status_code=status.HTTP_201_CREATED)
async def create_workspace(
    payload: WorkspaceCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Create a workspace. Caller becomes its first Manager."""
    return await svc.create_workspace(db, current_user, payload)


@router.get("/workspaces", response_model=list[WorkspaceOut])
async def list_workspaces(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """List workspaces the caller belongs to (workspace-switching data)."""
    return await svc.list_user_workspaces(db, current_user)


@router.post("/workspaces/accept-invitation", response_model=SwitchWorkspaceOut)
async def accept_invitation(
    payload: InvitationAccept,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Accept a workspace invitation by token and join with the invited role."""
    workspace, membership = await svc.accept_invitation(db, current_user, payload.token)
    return {
        "workspace": workspace,
        "role": membership.role,
        "membership_id": membership.id,
    }


@router.get("/workspaces/{workspace_id}", response_model=WorkspaceOut)
async def get_workspace(
    workspace_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    workspace, _ = await svc.get_workspace_for_member(db, workspace_id, current_user)
    return workspace


@router.post("/workspaces/{workspace_id}/switch", response_model=SwitchWorkspaceOut)
async def switch_workspace(
    workspace_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Switch context: returns the workspace + caller's role in it."""
    workspace, membership = await svc.get_workspace_for_member(db, workspace_id, current_user)
    return {
        "workspace": workspace,
        "role": membership.role,
        "membership_id": membership.id,
    }


@router.patch("/workspaces/{workspace_id}", response_model=WorkspaceOut)
async def update_workspace(
    workspace_id: uuid.UUID,
    payload: WorkspaceUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Manager only: update name, description, settings."""
    return await svc.update_workspace(db, workspace_id, current_user, payload)


@router.delete("/workspaces/{workspace_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workspace(
    workspace_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Manager only: soft-delete workspace. Access ends immediately."""
    await svc.delete_workspace(db, workspace_id, current_user)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/workspaces/{workspace_id}/members", response_model=list[MemberOut])
async def list_members(
    workspace_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    members = await svc.list_members(db, workspace_id, current_user)
    return [MemberOut.from_member(m) for m in members]


@router.patch("/workspaces/{workspace_id}/members/{member_id}/role", response_model=MemberOut)
async def update_member_role(
    workspace_id: uuid.UUID,
    member_id: uuid.UUID,
    payload: MemberRoleUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Manager only: assign manager/member role."""
    member = await svc.update_member_role(db, workspace_id, current_user, member_id, payload.role)
    return MemberOut.from_member(member)


@router.delete(
    "/workspaces/{workspace_id}/members/{member_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def remove_member(
    workspace_id: uuid.UUID,
    member_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await svc.remove_member(db, workspace_id, current_user, member_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.patch("/workspaces/{workspace_id}/members/me/preferences", response_model=MemberOut)
async def update_my_preferences(
    workspace_id: uuid.UUID,
    payload: MemberPreferencesUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Any member: update own workspace preferences."""
    member = await svc.update_member_preferences(db, workspace_id, current_user, payload.preferences)
    return MemberOut.from_member(member)


@router.post(
    "/workspaces/{workspace_id}/invitations",
    response_model=InvitationCreatedOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_invitation(
    workspace_id: uuid.UUID,
    payload: InvitationCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Manager only: invite by email. The accept token is returned once here so
    it can be shared with the invitee; it is never exposed by list endpoints."""
    return await svc.create_invitation(db, workspace_id, current_user, payload.email, payload.role)


@router.post(
    "/workspaces/{workspace_id}/invitations/link",
    response_model=InvitationCreatedOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_link_invitation(
    workspace_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Manager only: generate (or regenerate) this workspace's anyone-with-
    the-link invite. The newest link replaces the previous unconsumed one.
    The token is returned once here so it can be shared."""
    return await svc.create_link_invitation(db, workspace_id, current_user)


@router.get("/workspaces/{workspace_id}/invitations", response_model=list[InvitationOut])
async def list_invitations(
    workspace_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.list_invitations(db, workspace_id, current_user)


@router.post(
    "/workspaces/{workspace_id}/invitations/{invitation_id}/revoke",
    response_model=InvitationOut,
)
async def revoke_invitation(
    workspace_id: uuid.UUID,
    invitation_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Manager only: revoke a pending invitation."""
    return await svc.revoke_invitation(db, workspace_id, current_user, invitation_id)


@router.get("/workspaces/{workspace_id}/activity", response_model=list[ActivityOut])
async def list_activity(
    workspace_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Recent workspace activity records (members only)."""
    return await svc.list_activity(db, workspace_id, current_user, limit=limit, offset=offset)
