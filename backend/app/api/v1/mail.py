"""Inbox API: the in-app mail view over the workspace's connected mailbox.

Route shape:
  /api/v1/workspaces/{id}/mail/folders
  /api/v1/workspaces/{id}/mail/messages?folder_id=&query=&limit=
  /api/v1/workspaces/{id}/mail/messages/{message_id}
  /api/v1/workspaces/{id}/mail/messages/{message_id}/read

These read the same Outlook/Gmail connection the agent mail tools use
(app.integrations.mail). The provider token never leaves the backend; the
frontend only ever sees message content. No mailbox connected is reported
honestly as 409 with what to connect.
"""
import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, conflict
from app.database.session import get_db
from app.integrations import mail
from app.models.workspace import User
from app.security.identity import get_current_user
from app.security.permissions import require_membership

router = APIRouter(tags=["mail"])


def _mail_error(exc: Exception) -> AppError:
    if isinstance(exc, PermissionError):
        return conflict(str(exc))
    if isinstance(exc, mail.MailNotConnected):
        return conflict(str(exc))
    raise exc


@router.get("/workspaces/{workspace_id}/mail/folders")
async def list_mail_folders(
    workspace_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await require_membership(db, workspace_id, current_user)
    try:
        return await mail.inbox_folders(db, workspace_id)
    except (mail.MailNotConnected, PermissionError) as exc:
        raise _mail_error(exc)


@router.get("/workspaces/{workspace_id}/mail/messages")
async def list_mail_threads(
    workspace_id: uuid.UUID,
    folder_id: str = Query(default=""),
    query: str = Query(default=""),
    limit: int = Query(default=25, ge=1, le=50),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await require_membership(db, workspace_id, current_user)
    try:
        return await mail.inbox_threads(db, workspace_id, folder_id=folder_id, query=query, limit=limit)
    except (mail.MailNotConnected, PermissionError) as exc:
        raise _mail_error(exc)


@router.get("/workspaces/{workspace_id}/mail/messages/{message_id}")
async def get_mail_message(
    workspace_id: uuid.UUID,
    message_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await require_membership(db, workspace_id, current_user)
    try:
        return await mail.inbox_message(db, workspace_id, message_id)
    except (mail.MailNotConnected, PermissionError) as exc:
        raise _mail_error(exc)


@router.post("/workspaces/{workspace_id}/mail/messages/{message_id}/read")
async def mark_mail_read(
    workspace_id: uuid.UUID,
    message_id: str,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await require_membership(db, workspace_id, current_user)
    try:
        return await mail.mark_read(db, workspace_id, message_id)
    except (mail.MailNotConnected, PermissionError) as exc:
        raise _mail_error(exc)
