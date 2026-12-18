"""Phase 4 API: channels, conversations (DM/group), messages, reactions.

Route shape:
  /api/v1/workspaces/{workspace_id}/channels[...]
  /api/v1/workspaces/{workspace_id}/conversations[...]
  /api/v1/workspaces/{workspace_id}/conversations/{id}/messages[...]
Live delivery happens over WebSocket; these REST endpoints remain the
persistent source of truth.
"""
import uuid

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.session import get_db
from app.models.communication import Conversation, Message
from app.models.workspace import User
from app.schemas.communication import (
    ChannelCreate,
    ChannelUpdate,
    ConversationMemberOut,
    ConversationOut,
    DMCreate,
    GroupCreate,
    MemberAdd,
    MessageCreate,
    MessageOut,
    MessageUpdate,
    ReactionCreate,
    ReactionOut,
    ReadReceiptUpdate,
)
from app.security.identity import get_current_user
from app.services import communication_service as svc

router = APIRouter(tags=["communication"])


def _to_out(conversation: Conversation) -> ConversationOut:
    out = ConversationOut.model_validate(conversation)
    out.member_ids = [m.user_id for m in conversation.members]
    return out


def _message_out(message) -> MessageOut:
    out = MessageOut.model_validate(message)
    out.reply_count = len(message.replies) if message.replies else 0
    return out


# ---------------- Channels ----------------


@router.post(
    "/workspaces/{workspace_id}/channels",
    status_code=status.HTTP_201_CREATED,
)
async def create_channel(
    workspace_id: uuid.UUID,
    payload: ChannelCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    conversation = await svc.create_channel(db, workspace_id, current_user, payload)
    return _to_out(conversation)


@router.get("/workspaces/{workspace_id}/channels")
async def list_channels(
    workspace_id: uuid.UUID,
    search: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    conversations = await svc.list_channels(db, workspace_id, current_user, search=search)
    return [_to_out(c) for c in conversations]


@router.get("/workspaces/{workspace_id}/channels/{conversation_id}")
async def get_channel(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    conversation = await svc.get_channel(db, workspace_id, current_user, conversation_id)
    return _to_out(conversation)


@router.patch("/workspaces/{workspace_id}/channels/{conversation_id}")
async def update_channel(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    payload: ChannelUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    conversation = await svc.update_channel(db, workspace_id, current_user, conversation_id, payload)
    return _to_out(conversation)


@router.post("/workspaces/{workspace_id}/channels/{conversation_id}/archive")
async def archive_channel(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Manager only."""
    conversation = await svc.archive_channel(db, workspace_id, current_user, conversation_id)
    return _to_out(conversation)


@router.post("/workspaces/{workspace_id}/channels/{conversation_id}/join")
async def join_channel(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    member = await svc.join_channel(db, workspace_id, current_user, conversation_id)
    return ConversationMemberOut.model_validate(member)


@router.post("/workspaces/{workspace_id}/channels/{conversation_id}/leave", status_code=status.HTTP_204_NO_CONTENT)
async def leave_channel(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await svc.leave_channel(db, workspace_id, current_user, conversation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------- Conversations (DMs / groups) ----------------


@router.get("/workspaces/{workspace_id}/conversations")
async def list_my_conversations(
    workspace_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    conversations = await svc.list_my_conversations(db, workspace_id, current_user)
    return [_to_out(c) for c in conversations]


@router.post(
    "/workspaces/{workspace_id}/conversations/dm",
    status_code=status.HTTP_201_CREATED,
)
async def create_dm(
    workspace_id: uuid.UUID,
    payload: DMCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    conversation = await svc.get_or_create_dm(db, workspace_id, current_user, payload.user_id)
    return _to_out(conversation)


@router.post(
    "/workspaces/{workspace_id}/conversations/group",
    status_code=status.HTTP_201_CREATED,
)
async def create_group(
    workspace_id: uuid.UUID,
    payload: GroupCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    conversation = await svc.create_group_dm(db, workspace_id, current_user, payload)
    return _to_out(conversation)


@router.get("/workspaces/{workspace_id}/conversations/{conversation_id}")
async def get_conversation(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    conversation = await svc.get_conversation(db, workspace_id, current_user, conversation_id)
    return _to_out(conversation)


@router.get("/workspaces/{workspace_id}/conversations/{conversation_id}/members", response_model=list[ConversationMemberOut])
async def list_conversation_members(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.list_conversation_members(db, workspace_id, current_user, conversation_id)


@router.post("/workspaces/{workspace_id}/conversations/{conversation_id}/members", response_model=list[ConversationMemberOut], status_code=status.HTTP_201_CREATED)
async def add_conversation_members(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    payload: MemberAdd,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.add_conversation_members(db, workspace_id, current_user, conversation_id, payload.user_ids)


@router.delete("/workspaces/{workspace_id}/conversations/{conversation_id}/members/{member_user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_conversation_member(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    member_user_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await svc.remove_conversation_member(db, workspace_id, current_user, conversation_id, member_user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------- Messages ----------------


@router.post(
    "/workspaces/{workspace_id}/conversations/{conversation_id}/messages",
    status_code=status.HTTP_201_CREATED,
)
async def create_message(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    payload: MessageCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    message = await svc.create_message(db, workspace_id, current_user, conversation_id, payload)
    return _message_out(message)


@router.get("/workspaces/{workspace_id}/conversations/{conversation_id}/messages")
async def list_messages(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    response: Response,
    parent_id: uuid.UUID | None = Query(default=None),
    thread_root: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    before_id: uuid.UUID | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    messages, total = await svc.list_messages(
        db, workspace_id, current_user, conversation_id,
        parent_id=parent_id, thread_root=thread_root, limit=limit, offset=offset, before_id=before_id,
    )
    response.headers["X-Total-Count"] = str(total)
    out = [_message_out(m) for m in messages]
    if out and parent_id is None:
        # The channel hides thread replies, so each message carries its real
        # reply count (replies themselves are not loaded for every message).
        counts = dict(
            (
                await db.execute(
                    select(Message.parent_id, func.count(Message.id))
                    .where(Message.parent_id.in_([m.id for m in messages]))
                    .group_by(Message.parent_id)
                )
            ).all()
        )
        for item in out:
            item.reply_count = int(counts.get(item.id, 0))
    return out


@router.get("/workspaces/{workspace_id}/conversations/{conversation_id}/messages/pinned")
async def list_pinned_messages(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    messages = await svc.list_pinned_messages(db, workspace_id, current_user, conversation_id)
    return [_message_out(m) for m in messages]


@router.get("/workspaces/{workspace_id}/conversations/{conversation_id}/messages/{message_id}/thread")
async def list_thread(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    messages = await svc.list_thread(db, workspace_id, current_user, conversation_id, message_id)
    return [_message_out(m) for m in messages]


@router.get("/workspaces/{workspace_id}/conversations/{conversation_id}/messages/{message_id}")
async def get_message(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    message = await svc.get_message(db, workspace_id, current_user, conversation_id, message_id)
    return _message_out(message)


@router.patch("/workspaces/{workspace_id}/conversations/{conversation_id}/messages/{message_id}")
async def update_message(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    payload: MessageUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    message = await svc.update_message(db, workspace_id, current_user, conversation_id, message_id, payload)
    return _message_out(message)


@router.delete("/workspaces/{workspace_id}/conversations/{conversation_id}/messages/{message_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_message(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await svc.delete_message(db, workspace_id, current_user, conversation_id, message_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/workspaces/{workspace_id}/conversations/{conversation_id}/messages/{message_id}/pin")
async def pin_message(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    message = await svc.pin_message(db, workspace_id, current_user, conversation_id, message_id)
    return _message_out(message)


@router.post("/workspaces/{workspace_id}/conversations/{conversation_id}/messages/{message_id}/unpin")
async def unpin_message(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    message = await svc.unpin_message(db, workspace_id, current_user, conversation_id, message_id)
    return _message_out(message)


@router.post("/workspaces/{workspace_id}/conversations/{conversation_id}/messages/{message_id}/reactions", response_model=ReactionOut, status_code=status.HTTP_201_CREATED)
async def add_reaction(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    payload: ReactionCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await svc.add_reaction(db, workspace_id, current_user, conversation_id, message_id, payload.emoji)


@router.delete("/workspaces/{workspace_id}/conversations/{conversation_id}/messages/{message_id}/reactions", status_code=status.HTTP_204_NO_CONTENT)
async def remove_reaction(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    payload: ReactionCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await svc.remove_reaction(db, workspace_id, current_user, conversation_id, message_id, payload.emoji)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------- Read receipts ----------------


@router.post("/workspaces/{workspace_id}/conversations/{conversation_id}/read")
async def mark_read(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    payload: ReadReceiptUpdate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    member = await svc.mark_read(db, workspace_id, current_user, conversation_id, payload.message_id)
    return ConversationMemberOut.model_validate(member)


@router.get("/workspaces/{workspace_id}/conversations/{conversation_id}/unread-count")
async def unread_count(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    count = await svc.unread_count(db, workspace_id, current_user, conversation_id)
    return {"conversation_id": str(conversation_id), "unread_count": count}
