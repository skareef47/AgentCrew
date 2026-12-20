"""Phase 4 business logic: channels, conversations (DM/group), messages.

Every function takes workspace_id and re-checks membership through the
Phase 2 permission helpers. Conversation-level access additionally requires
ConversationMember rows. After each committed mutation the service broadcasts
a realtime event through the WebSocket manager (and Redis pub/sub), so live
clients update without polling.
"""
from __future__ import annotations

import re
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import bad_request, conflict, forbidden, not_found
from app.database.base import utcnow
from app.models.communication import (
    ChannelVisibility,
    Conversation,
    ConversationKind,
    ConversationMember,
    Message,
    MessageReaction,
)
from app.models.workspace import User, WorkspaceRole
from app.schemas.communication import (
    ChannelCreate,
    ChannelUpdate,
    GroupCreate,
    MessageCreate,
    MessageUpdate,
)
from app.schemas.workspace import slugify
from app.security.permissions import get_membership, require_manager, require_membership
from app.services.workspace_service import record_activity
from app.websockets import presence
from app.websockets.manager import manager as ws_manager


# ---------------- helpers ----------------


def _slugify_channel(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    return slug[:120] or "channel"


def _message_event(action: str, message: Message) -> dict:
    return {
        "type": "message",
        "action": action,
        "conversation_id": str(message.conversation_id),
        "message_id": str(message.id),
        "author_id": str(message.author_id),
        "parent_id": str(message.parent_id) if message.parent_id else None,
        "body": message.body,
        "swarm_run_id": str(message.swarm_run_id) if message.swarm_run_id else None,
        "created_at": message.created_at.isoformat() if message.created_at else None,
    }


async def _unique_channel_slug(db: AsyncSession, workspace_id: uuid.UUID, base: str) -> str:
    slug = base
    counter = 2
    while True:
        result = await db.execute(
            select(Conversation).where(
                Conversation.workspace_id == workspace_id,
                Conversation.slug == slug,
                Conversation.deleted_at.is_(None),
            )
        )
        if result.scalar_one_or_none() is None:
            return slug
        slug = f"{base}-{counter}"
        counter += 1


async def _get_conversation_in_workspace(
    db: AsyncSession, workspace_id: uuid.UUID, conversation_id: uuid.UUID
) -> Conversation:
    result = await db.execute(
        select(Conversation)
        .options(selectinload(Conversation.members))
        .where(
            Conversation.id == conversation_id,
            Conversation.workspace_id == workspace_id,
            Conversation.deleted_at.is_(None),
        )
    )
    conversation = result.scalar_one_or_none()
    if conversation is None:
        raise not_found("Conversation not found in this workspace")
    return conversation


async def _get_conversation_member(
    db: AsyncSession, conversation_id: uuid.UUID, user_id: uuid.UUID
) -> ConversationMember | None:
    result = await db.execute(
        select(ConversationMember).where(
            ConversationMember.conversation_id == conversation_id,
            ConversationMember.user_id == user_id,
        )
    )
    return result.scalar_one_or_none()


async def require_conversation_member(
    db: AsyncSession, workspace_id: uuid.UUID, conversation_id: uuid.UUID, user: User
) -> ConversationMember:
    """Workspace membership first (403/404), then conversation access.

    Public channels are readable by any workspace member; posting requires
    joining. Private channels, DMs and groups always require an explicit
    ConversationMember row.
    """
    await require_membership(db, workspace_id, user)
    conversation = await _get_conversation_in_workspace(db, workspace_id, conversation_id)
    if conversation.archived_at is not None:
        raise forbidden("This conversation is archived")
    member = await _get_conversation_member(db, conversation_id, user.id)
    if member is not None:
        return member
    if conversation.kind == ConversationKind.CHANNEL and conversation.visibility == ChannelVisibility.PUBLIC:
        raise forbidden("Join this channel to participate")
    raise forbidden("You are not a member of this conversation")


async def require_conversation_access(
    db: AsyncSession, workspace_id: uuid.UUID, conversation_id: uuid.UUID, user: User
) -> Conversation:
    """Read access: members always; public-channel members may also read."""
    await require_membership(db, workspace_id, user)
    conversation = await _get_conversation_in_workspace(db, workspace_id, conversation_id)
    member = await _get_conversation_member(db, conversation_id, user.id)
    if member is not None:
        return conversation
    if conversation.kind == ConversationKind.CHANNEL and conversation.visibility == ChannelVisibility.PUBLIC:
        return conversation
    raise forbidden("You are not a member of this conversation")


async def _validate_workspace_members(
    db: AsyncSession, workspace_id: uuid.UUID, user_ids: list[uuid.UUID]
) -> list[uuid.UUID]:
    unique: list[uuid.UUID] = []
    seen: set[uuid.UUID] = set()
    for uid in user_ids:
        if uid not in seen:
            seen.add(uid)
            unique.append(uid)
    for uid in unique:
        if await get_membership(db, workspace_id, uid) is None:
            raise bad_request("All members must belong to this workspace")
    return unique


async def _member_ids(db: AsyncSession, conversation_id: uuid.UUID) -> list[uuid.UUID]:
    result = await db.execute(
        select(ConversationMember.user_id).where(
            ConversationMember.conversation_id == conversation_id
        )
    )
    return list(result.scalars().all())


async def _add_member(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    user_id: uuid.UUID,
    role: str = "member",
) -> ConversationMember:
    member = ConversationMember(
        workspace_id=workspace_id,
        conversation_id=conversation_id,
        user_id=user_id,
        role=role,
    )
    db.add(member)
    await db.flush()
    return member


async def _broadcast(db: AsyncSession, workspace_id: uuid.UUID, conversation_id: uuid.UUID, event: dict) -> None:
    """Fan out to connected sockets for this conversation + workspace members."""
    member_ids = await _member_ids(db, conversation_id)
    await ws_manager.broadcast_conversation(workspace_id, conversation_id, event)
    await ws_manager.broadcast_workspace_members(workspace_id, member_ids, event)
    await presence.publish_event(str(workspace_id), event)


async def _get_message_in_conversation(
    db: AsyncSession, workspace_id: uuid.UUID, conversation_id: uuid.UUID, message_id: uuid.UUID
) -> Message:
    result = await db.execute(
        select(Message)
        .options(selectinload(Message.reactions), selectinload(Message.replies))
        .where(
            Message.id == message_id,
            Message.conversation_id == conversation_id,
            Message.workspace_id == workspace_id,
            Message.deleted_at.is_(None),
        )
    )
    message = result.scalar_one_or_none()
    if message is None:
        raise not_found("Message not found in this conversation")
    return message


# ---------------- Channels ----------------


async def create_channel(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, payload: ChannelCreate
) -> Conversation:
    await require_membership(db, workspace_id, user)
    member_ids = await _validate_workspace_members(db, workspace_id, payload.member_ids)
    base_slug = _slugify_channel(payload.slug or payload.name)
    slug = await _unique_channel_slug(db, workspace_id, base_slug)

    conversation = Conversation(
        workspace_id=workspace_id,
        kind=ConversationKind.CHANNEL,
        name=payload.name,
        slug=slug,
        description=payload.description,
        topic=payload.topic,
        visibility=payload.visibility,
        created_by_id=user.id,
    )
    db.add(conversation)
    await db.flush()

    await _add_member(db, workspace_id, conversation.id, user.id, role="admin")
    for uid in member_ids:
        if uid != user.id:
            await _add_member(db, workspace_id, conversation.id, uid)

    await record_activity(db, workspace_id, user.id, "channel.created", "conversation", conversation.id)
    await db.commit()

    result = await db.execute(
        select(Conversation)
        .options(selectinload(Conversation.members))
        .where(Conversation.id == conversation.id)
    )
    conversation = result.scalar_one()

    event = {
        "type": "conversation",
        "action": "created",
        "conversation_id": str(conversation.id),
        "kind": conversation.kind.value,
        "name": conversation.name,
    }
    await _broadcast(db, workspace_id, conversation.id, event)
    return conversation


async def list_channels(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, search: str | None = None
) -> list[Conversation]:
    await require_membership(db, workspace_id, user)
    stmt = (
        select(Conversation)
        .options(selectinload(Conversation.members))
        .where(
            Conversation.workspace_id == workspace_id,
            Conversation.kind == ConversationKind.CHANNEL,
            Conversation.deleted_at.is_(None),
        )
        .order_by(Conversation.name.asc())
    )
    if search:
        stmt = stmt.where(Conversation.name.ilike(f"%{search}%"))
    result = await db.execute(stmt)
    conversations = list(result.scalars().unique().all())

    memberships_result = await db.execute(
        select(ConversationMember.conversation_id).where(
            ConversationMember.workspace_id == workspace_id,
            ConversationMember.user_id == user.id,
        )
    )
    joined = set(memberships_result.scalars().all())
    visible = [
        c for c in conversations
        if c.visibility == ChannelVisibility.PUBLIC or c.id in joined
    ]
    return visible


async def get_channel(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, conversation_id: uuid.UUID
) -> Conversation:
    await require_membership(db, workspace_id, user)
    conversation = await _get_conversation_in_workspace(db, workspace_id, conversation_id)
    if conversation.kind != ConversationKind.CHANNEL:
        raise not_found("Channel not found in this workspace")
    if conversation.visibility == ChannelVisibility.PRIVATE:
        member = await _get_conversation_member(db, conversation_id, user.id)
        if member is None:
            raise forbidden("You are not a member of this conversation")
    return conversation


async def update_channel(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    conversation_id: uuid.UUID,
    payload: ChannelUpdate,
) -> Conversation:
    membership = await require_membership(db, workspace_id, user)
    conversation = await _get_conversation_in_workspace(db, workspace_id, conversation_id)
    if conversation.kind != ConversationKind.CHANNEL:
        raise not_found("Channel not found in this workspace")
    member = await _get_conversation_member(db, conversation_id, user.id)
    is_ws_manager = membership.role == WorkspaceRole.MANAGER
    is_conv_admin = member is not None and member.role == "admin"
    if not (is_ws_manager or is_conv_admin or (member is not None and conversation.created_by_id == user.id)):
        raise forbidden("Only a Manager or channel admin can update this channel")

    if payload.name is not None:
        conversation.name = payload.name
    if payload.description is not None:
        conversation.description = payload.description
    if payload.topic is not None:
        conversation.topic = payload.topic
    if payload.visibility is not None:
        if payload.visibility == ChannelVisibility.PRIVATE and conversation.visibility == ChannelVisibility.PUBLIC:
            # Going private: only conversation members keep access (automatic
            # via require_conversation_access rules).
            pass
        conversation.visibility = payload.visibility

    await record_activity(db, workspace_id, user.id, "channel.updated", "conversation", conversation.id)
    await db.commit()
    result = await db.execute(
        select(Conversation)
        .options(selectinload(Conversation.members))
        .where(Conversation.id == conversation.id)
    )
    conversation = result.scalar_one()
    await _broadcast(
        db, workspace_id, conversation.id,
        {"type": "conversation", "action": "updated", "conversation_id": str(conversation.id), "name": conversation.name},
    )
    return conversation


async def archive_channel(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, conversation_id: uuid.UUID
) -> Conversation:
    await require_manager(db, workspace_id, user)
    conversation = await _get_conversation_in_workspace(db, workspace_id, conversation_id)
    if conversation.kind != ConversationKind.CHANNEL:
        raise not_found("Channel not found in this workspace")
    conversation.archived_at = utcnow()
    await record_activity(db, workspace_id, user.id, "channel.archived", "conversation", conversation.id)
    await db.commit()
    result = await db.execute(
        select(Conversation)
        .options(selectinload(Conversation.members))
        .where(Conversation.id == conversation.id)
    )
    conversation = result.scalar_one()
    await _broadcast(
        db, workspace_id, conversation.id,
        {"type": "conversation", "action": "archived", "conversation_id": str(conversation.id)},
    )
    return conversation


async def join_channel(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, conversation_id: uuid.UUID
) -> ConversationMember:
    await require_membership(db, workspace_id, user)
    conversation = await _get_conversation_in_workspace(db, workspace_id, conversation_id)
    if conversation.kind != ConversationKind.CHANNEL:
        raise not_found("Channel not found in this workspace")
    if conversation.archived_at is not None:
        raise forbidden("This channel is archived")
    existing = await _get_conversation_member(db, conversation_id, user.id)
    if existing is not None:
        return existing
    if conversation.visibility == ChannelVisibility.PRIVATE:
        raise forbidden("This is a private channel")
    member = await _add_member(db, workspace_id, conversation_id, user.id)
    await record_activity(db, workspace_id, user.id, "channel.joined", "conversation", conversation_id)
    await db.commit()
    await db.refresh(member)
    await _broadcast(
        db, workspace_id, conversation_id,
        {"type": "conversation", "action": "member_joined", "conversation_id": str(conversation_id), "user_id": str(user.id)},
    )
    return member


async def leave_channel(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, conversation_id: uuid.UUID
) -> None:
    await require_membership(db, workspace_id, user)
    conversation = await _get_conversation_in_workspace(db, workspace_id, conversation_id)
    if conversation.kind != ConversationKind.CHANNEL:
        raise not_found("Channel not found in this workspace")
    member = await _get_conversation_member(db, conversation_id, user.id)
    if member is None:
        raise not_found("You are not a member of this channel")
    await db.delete(member)
    await record_activity(db, workspace_id, user.id, "channel.left", "conversation", conversation_id)
    await db.commit()
    await _broadcast(
        db, workspace_id, conversation_id,
        {"type": "conversation", "action": "member_left", "conversation_id": str(conversation_id), "user_id": str(user.id)},
    )


# ---------------- Conversation members ----------------


async def list_conversation_members(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, conversation_id: uuid.UUID
) -> list[ConversationMember]:
    await require_conversation_access(db, workspace_id, conversation_id, user)
    result = await db.execute(
        select(ConversationMember).where(
            ConversationMember.conversation_id == conversation_id
        ).order_by(ConversationMember.created_at.asc())
    )
    return list(result.scalars().all())


async def add_conversation_members(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    conversation_id: uuid.UUID,
    user_ids: list[uuid.UUID],
) -> list[ConversationMember]:
    membership = await require_membership(db, workspace_id, user)
    conversation = await _get_conversation_in_workspace(db, workspace_id, conversation_id)
    if conversation.archived_at is not None:
        raise forbidden("This conversation is archived")
    actor = await _get_conversation_member(db, conversation_id, user.id)
    is_manager = membership.role == WorkspaceRole.MANAGER
    is_admin = actor is not None and actor.role == "admin"
    if actor is None and not is_manager:
        raise forbidden("Only conversation members can add people")
    if conversation.kind == ConversationKind.DM:
        raise bad_request("A 1:1 DM already has both participants")
    if conversation.kind == ConversationKind.CHANNEL and conversation.visibility == ChannelVisibility.PRIVATE and not (is_manager or is_admin):
        raise forbidden("Only a Manager or channel admin can add members to a private channel")

    validated = await _validate_workspace_members(db, workspace_id, user_ids)
    added: list[ConversationMember] = []
    for uid in validated:
        if await _get_conversation_member(db, conversation_id, uid) is None:
            added.append(await _add_member(db, workspace_id, conversation_id, uid))
    await record_activity(db, workspace_id, user.id, "conversation.members_added", "conversation", conversation_id)
    await db.commit()
    for member in added:
        await db.refresh(member)
    await _broadcast(
        db, workspace_id, conversation_id,
        {
            "type": "conversation",
            "action": "members_added",
            "conversation_id": str(conversation_id),
            "user_ids": [str(m.user_id) for m in added],
        },
    )
    return added


async def remove_conversation_member(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    conversation_id: uuid.UUID,
    member_user_id: uuid.UUID,
) -> None:
    membership = await require_membership(db, workspace_id, user)
    conversation = await _get_conversation_in_workspace(db, workspace_id, conversation_id)
    if conversation.kind == ConversationKind.DM:
        raise bad_request("DM participants cannot be removed")
    actor = await _get_conversation_member(db, conversation_id, user.id)
    is_manager = membership.role == WorkspaceRole.MANAGER
    is_admin = actor is not None and actor.role == "admin"
    if user.id != member_user_id and not (is_manager or is_admin):
        raise forbidden("Only a Manager or conversation admin can remove other members")
    target = await _get_conversation_member(db, conversation_id, member_user_id)
    if target is None:
        raise not_found("Member not found in this conversation")
    await db.delete(target)
    await record_activity(db, workspace_id, user.id, "conversation.member_removed", "conversation", conversation_id)
    await db.commit()
    await _broadcast(
        db, workspace_id, conversation_id,
        {"type": "conversation", "action": "member_removed", "conversation_id": str(conversation_id), "user_id": str(member_user_id)},
    )


# ---------------- DMs / group DMs ----------------


async def get_or_create_dm(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, other_user_id: uuid.UUID
) -> Conversation:
    await require_membership(db, workspace_id, user)
    if other_user_id == user.id:
        raise bad_request("Cannot create a DM with yourself")
    # An agent's system user is not a workspace member (it is the agent that
    # belongs to the workspace), so allow a DM with either a member or an
    # active agent of this workspace. Anyone else is refused.
    if await get_membership(db, workspace_id, other_user_id) is None:
        from app.models.agent import Agent

        agent = (
            await db.execute(
                select(Agent.id).where(
                    Agent.workspace_id == workspace_id,
                    Agent.system_user_id == other_user_id,
                    Agent.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if agent is None:
            raise bad_request("All members must belong to this workspace")

    # Find an existing 1:1 DM between exactly these two users.
    result = await db.execute(
        select(Conversation)
        .options(selectinload(Conversation.members))
        .where(
            Conversation.workspace_id == workspace_id,
            Conversation.kind == ConversationKind.DM,
            Conversation.deleted_at.is_(None),
        )
    )
    for candidate in result.scalars().unique().all():
        member_ids = {m.user_id for m in candidate.members}
        if member_ids == {user.id, other_user_id}:
            return candidate

    conversation = Conversation(
        workspace_id=workspace_id,
        kind=ConversationKind.DM,
        name="",
        slug=None,
        visibility=ChannelVisibility.PRIVATE,
        created_by_id=user.id,
    )
    db.add(conversation)
    await db.flush()
    await _add_member(db, workspace_id, conversation.id, user.id)
    await _add_member(db, workspace_id, conversation.id, other_user_id)
    await record_activity(db, workspace_id, user.id, "dm.created", "conversation", conversation.id)
    await db.commit()

    result = await db.execute(
        select(Conversation)
        .options(selectinload(Conversation.members))
        .where(Conversation.id == conversation.id)
    )
    conversation = result.scalar_one()
    await _broadcast(
        db, workspace_id, conversation.id,
        {"type": "conversation", "action": "created", "conversation_id": str(conversation.id), "kind": "dm"},
    )
    return conversation


async def create_group_dm(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, payload: GroupCreate
) -> Conversation:
    await require_membership(db, workspace_id, user)
    if len(payload.member_ids) < 2:
        raise bad_request("A group DM needs at least two other members")
    member_ids = await _validate_workspace_members(db, workspace_id, payload.member_ids)

    conversation = Conversation(
        workspace_id=workspace_id,
        kind=ConversationKind.GROUP,
        name=payload.name,
        slug=None,
        visibility=ChannelVisibility.PRIVATE,
        created_by_id=user.id,
    )
    db.add(conversation)
    await db.flush()
    await _add_member(db, workspace_id, conversation.id, user.id, role="admin")
    for uid in member_ids:
        if uid != user.id:
            await _add_member(db, workspace_id, conversation.id, uid)
    await record_activity(db, workspace_id, user.id, "group_dm.created", "conversation", conversation.id)
    await db.commit()

    result = await db.execute(
        select(Conversation)
        .options(selectinload(Conversation.members))
        .where(Conversation.id == conversation.id)
    )
    conversation = result.scalar_one()
    await _broadcast(
        db, workspace_id, conversation.id,
        {"type": "conversation", "action": "created", "conversation_id": str(conversation.id), "kind": "group", "name": conversation.name},
    )
    return conversation


async def list_my_conversations(
    db: AsyncSession, workspace_id: uuid.UUID, user: User
) -> list[Conversation]:
    await require_membership(db, workspace_id, user)
    result = await db.execute(
        select(Conversation)
        .options(selectinload(Conversation.members))
        .join(ConversationMember, ConversationMember.conversation_id == Conversation.id)
        .where(
            Conversation.workspace_id == workspace_id,
            Conversation.deleted_at.is_(None),
            ConversationMember.user_id == user.id,
        )
        .order_by(Conversation.updated_at.desc())
    )
    return list(result.scalars().unique().all())


async def get_conversation(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, conversation_id: uuid.UUID
) -> Conversation:
    return await require_conversation_access(db, workspace_id, conversation_id, user)


# ---------------- Messages ----------------


async def create_message(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    conversation_id: uuid.UUID,
    payload: MessageCreate,
) -> Message:
    await require_conversation_member(db, workspace_id, conversation_id, user)
    conversation = await _get_conversation_in_workspace(db, workspace_id, conversation_id)

    has_body = bool(payload.body.strip())
    has_attachment = bool(payload.attachments)
    has_voice = payload.voice_duration_seconds is not None
    if not (has_body or has_attachment or has_voice):
        raise bad_request("Message must contain text, an attachment, or voice metadata")

    if payload.parent_id is not None:
        parent = await _get_message_in_conversation(
            db, workspace_id, conversation_id, payload.parent_id
        )
        if parent.parent_id is not None:
            raise bad_request("Replies to replies are not supported; reply to the top-level message")

    mention_ids = await _validate_workspace_members(db, workspace_id, payload.mention_user_ids)

    # "@everyone" scope chosen in the composer. people/both: notify every
    # other conversation member. agents/both: the router below runs every
    # linked agent (its @everyone expansion). people-only never wakes agents.
    everyone_scope = payload.everyone_scope
    if everyone_scope in ("people", "both") and re.search(r"@everyone\b", payload.body, re.I):
        member_rows = await db.execute(
            select(ConversationMember.user_id).where(
                ConversationMember.conversation_id == conversation_id
            )
        )
        for uid in member_rows.scalars().all():
            if uid != user.id and uid not in mention_ids:
                mention_ids.append(uid)

    message = Message(
        workspace_id=workspace_id,
        conversation_id=conversation_id,
        author_id=user.id,
        body=payload.body,
        parent_id=payload.parent_id,
        attachments=payload.attachments,
        mentions=[str(u) for u in mention_ids],
        voice_duration_seconds=payload.voice_duration_seconds,
    )
    db.add(message)
    await db.flush()
    await record_activity(db, workspace_id, user.id, "message.created", "conversation", conversation_id)
    await db.commit()

    result = await db.execute(
        select(Message)
        .options(selectinload(Message.reactions), selectinload(Message.replies))
        .where(Message.id == message.id)
    )
    message = result.scalar_one()
    # Touch conversation updated_at so conversation lists sort by activity.
    conversation.updated_at = utcnow()
    await db.commit()

    await _broadcast(db, workspace_id, conversation_id, _message_event("created", message))
    for uid in mention_ids:
        if uid != user.id:
            await ws_manager.send_to_user(
                workspace_id, uid,
                {
                    "type": "notification",
                    "action": "mention",
                    "conversation_id": str(conversation_id),
                    "message_id": str(message.id),
                    "mentioned_user_id": str(uid),
                },
            )
    # Phase 5 smart router: queue agent runs for mention/always-linked agents.
    # Agent-authored messages never trigger routing (no agent loops).
    # "@everyone" with scope=people notifies humans only — agents stay quiet.
    if body_text := (message.body or "").strip():
        agents_blocked = (
            everyone_scope == "people" and re.search(r"@everyone\b", body_text, re.I)
        )
        if not agents_blocked:
            try:
                from app.services.agent_service import route_human_message

                # A 1:1 DM with an agent is a personal chat: the other
                # member is the agent, so it answers without being tagged.
                direct_agent_id = None
                if conversation.kind == ConversationKind.DM:
                    from app.models.agent import Agent

                    other_id = (
                        await db.execute(
                            select(ConversationMember.user_id).where(
                                ConversationMember.conversation_id == conversation_id,
                                ConversationMember.user_id != user.id,
                            )
                        )
                    ).scalars().first()
                    if other_id is not None:
                        direct_agent_id = (
                            await db.execute(
                                select(Agent.id).where(
                                    Agent.workspace_id == workspace_id,
                                    Agent.system_user_id == other_id,
                                    Agent.deleted_at.is_(None),
                                    Agent.is_active.is_(True),
                                )
                            )
                        ).scalar_one_or_none()
                await route_human_message(
                    db, workspace_id, conversation_id, body_text, user.id,
                    trigger_message_id=message.id, direct_agent_id=direct_agent_id,
                )
            except Exception:
                pass  # routing must never break message creation

    # Phase 9: publish the message event (identifiers only, never the body).
    # Automation-posted messages carry depth 1+, which the loop guard counts.
    try:
        from app.automation import events as automation_events

        depth = automation_events.current_depth()
        await automation_events.publish(
            db,
            workspace_id,
            "message.posted",
            {
                "message": {
                    "id": str(message.id),
                    "conversation_id": str(conversation_id),
                    "author_id": str(user.id),
                    "is_thread_reply": message.parent_id is not None,
                }
            },
            actor_id=user.id,
            depth=depth,
            caused_by_execution_id=automation_events.current_execution_id(),
        )
    except Exception:
        pass  # automation must never break message creation
    return message


async def list_messages(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    conversation_id: uuid.UUID,
    parent_id: uuid.UUID | None = None,
    thread_root: bool = False,
    limit: int = 50,
    offset: int = 0,
    before_id: uuid.UUID | None = None,
) -> tuple[list[Message], int]:
    await require_conversation_access(db, workspace_id, conversation_id, user)

    stmt = (
        select(Message)
        .options(selectinload(Message.reactions), selectinload(Message.replies))
        .where(
            Message.conversation_id == conversation_id,
            Message.workspace_id == workspace_id,
            Message.deleted_at.is_(None),
        )
    )
    if thread_root:
        stmt = stmt.where(Message.parent_id.is_(None))
    elif parent_id is not None:
        stmt = stmt.where(Message.parent_id == parent_id)
    else:
        stmt = stmt.where(Message.parent_id.is_(None))

    count_stmt = select(func.count(Message.id)).where(
        Message.conversation_id == conversation_id,
        Message.workspace_id == workspace_id,
        Message.deleted_at.is_(None),
    )
    if parent_id is not None:
        count_stmt = count_stmt.where(Message.parent_id == parent_id)
    else:
        count_stmt = count_stmt.where(Message.parent_id.is_(None))
    total = (await db.execute(count_stmt)).scalar_one()

    if before_id is not None:
        cursor_result = await db.execute(
            select(Message.created_at).where(
                Message.id == before_id, Message.conversation_id == conversation_id
            )
        )
        cursor_at = cursor_result.scalar_one_or_none()
        if cursor_at is not None:
            stmt = stmt.where(Message.created_at < cursor_at)

    stmt = stmt.order_by(Message.created_at.desc()).limit(limit).offset(offset)
    result = await db.execute(stmt)
    messages = list(result.scalars().unique().all())
    messages.reverse()  # newest page, chronological display order
    return messages, total


async def get_message(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
) -> Message:
    await require_conversation_access(db, workspace_id, conversation_id, user)
    return await _get_message_in_conversation(db, workspace_id, conversation_id, message_id)


async def update_message(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    payload: MessageUpdate,
) -> Message:
    membership = await require_membership(db, workspace_id, user)
    await require_conversation_access(db, workspace_id, conversation_id, user)
    message = await _get_message_in_conversation(db, workspace_id, conversation_id, message_id)
    if message.author_id != user.id and membership.role != WorkspaceRole.MANAGER:
        raise forbidden("Only the author or a Manager can edit this message")
    message.body = payload.body.strip()
    message.edited_at = utcnow()
    await db.commit()

    result = await db.execute(
        select(Message)
        .options(selectinload(Message.reactions), selectinload(Message.replies))
        .where(Message.id == message.id)
    )
    message = result.scalar_one()
    await _broadcast(db, workspace_id, conversation_id, _message_event("updated", message))
    return message


async def delete_message(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
) -> None:
    membership = await require_membership(db, workspace_id, user)
    await require_conversation_access(db, workspace_id, conversation_id, user)
    message = await _get_message_in_conversation(db, workspace_id, conversation_id, message_id)
    if message.author_id != user.id and membership.role != WorkspaceRole.MANAGER:
        raise forbidden("Only the author or a Manager can delete this message")
    message.deleted_at = utcnow()
    await db.commit()
    await _broadcast(
        db, workspace_id, conversation_id,
        {
            "type": "message",
            "action": "deleted",
            "conversation_id": str(conversation_id),
            "message_id": str(message_id),
        },
    )


async def pin_message(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, conversation_id: uuid.UUID, message_id: uuid.UUID
) -> Message:
    await require_conversation_member(db, workspace_id, conversation_id, user)
    message = await _get_message_in_conversation(db, workspace_id, conversation_id, message_id)
    message.pinned_at = utcnow()
    message.pinned_by_id = user.id
    await db.commit()
    result = await db.execute(
        select(Message)
        .options(selectinload(Message.reactions), selectinload(Message.replies))
        .where(Message.id == message.id)
    )
    message = result.scalar_one()
    await _broadcast(db, workspace_id, conversation_id, _message_event("pinned", message))
    return message


async def unpin_message(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, conversation_id: uuid.UUID, message_id: uuid.UUID
) -> Message:
    await require_conversation_member(db, workspace_id, conversation_id, user)
    message = await _get_message_in_conversation(db, workspace_id, conversation_id, message_id)
    message.pinned_at = None
    message.pinned_by_id = None
    await db.commit()
    result = await db.execute(
        select(Message)
        .options(selectinload(Message.reactions), selectinload(Message.replies))
        .where(Message.id == message.id)
    )
    message = result.scalar_one()
    await _broadcast(db, workspace_id, conversation_id, _message_event("unpinned", message))
    return message


async def list_pinned_messages(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, conversation_id: uuid.UUID
) -> list[Message]:
    await require_conversation_access(db, workspace_id, conversation_id, user)
    result = await db.execute(
        select(Message)
        .options(selectinload(Message.reactions), selectinload(Message.replies))
        .where(
            Message.conversation_id == conversation_id,
            Message.workspace_id == workspace_id,
            Message.deleted_at.is_(None),
            Message.pinned_at.is_not(None),
        )
        .order_by(Message.pinned_at.desc())
    )
    return list(result.scalars().unique().all())


async def list_thread(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, conversation_id: uuid.UUID, parent_id: uuid.UUID
) -> list[Message]:
    await require_conversation_access(db, workspace_id, conversation_id, user)
    await _get_message_in_conversation(db, workspace_id, conversation_id, parent_id)
    result = await db.execute(
        select(Message)
        .options(selectinload(Message.reactions), selectinload(Message.replies))
        .where(
            Message.conversation_id == conversation_id,
            Message.workspace_id == workspace_id,
            Message.deleted_at.is_(None),
            Message.parent_id == parent_id,
        )
        .order_by(Message.created_at.asc())
    )
    return list(result.scalars().unique().all())


# ---------------- Reactions ----------------


async def add_reaction(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    emoji: str,
) -> MessageReaction:
    await require_conversation_member(db, workspace_id, conversation_id, user)
    message = await _get_message_in_conversation(db, workspace_id, conversation_id, message_id)
    existing_result = await db.execute(
        select(MessageReaction).where(
            MessageReaction.message_id == message_id,
            MessageReaction.user_id == user.id,
            MessageReaction.emoji == emoji,
        )
    )
    existing = existing_result.scalar_one_or_none()
    if existing is not None:
        raise conflict("You already reacted with this emoji")
    reaction = MessageReaction(
        workspace_id=workspace_id,
        conversation_id=conversation_id,
        message_id=message.id,
        user_id=user.id,
        emoji=emoji,
    )
    db.add(reaction)
    await db.commit()
    await db.refresh(reaction)
    await _broadcast(
        db, workspace_id, conversation_id,
        {
            "type": "reaction",
            "action": "added",
            "conversation_id": str(conversation_id),
            "message_id": str(message_id),
            "user_id": str(user.id),
            "emoji": emoji,
        },
    )
    return reaction


async def remove_reaction(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    emoji: str,
) -> None:
    await require_conversation_member(db, workspace_id, conversation_id, user)
    await _get_message_in_conversation(db, workspace_id, conversation_id, message_id)
    result = await db.execute(
        select(MessageReaction).where(
            MessageReaction.message_id == message_id,
            MessageReaction.user_id == user.id,
            MessageReaction.emoji == emoji,
        )
    )
    reaction = result.scalar_one_or_none()
    if reaction is None:
        raise not_found("Reaction not found")
    await db.delete(reaction)
    await db.commit()
    await _broadcast(
        db, workspace_id, conversation_id,
        {
            "type": "reaction",
            "action": "removed",
            "conversation_id": str(conversation_id),
            "message_id": str(message_id),
            "user_id": str(user.id),
            "emoji": emoji,
        },
    )


# ---------------- Read receipts ----------------


async def mark_read(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    conversation_id: uuid.UUID,
    message_id: uuid.UUID | None,
) -> ConversationMember:
    member = await require_conversation_member(db, workspace_id, conversation_id, user)
    now = utcnow()
    member.last_read_at = now
    if message_id is not None:
        message = await _get_message_in_conversation(db, workspace_id, conversation_id, message_id)
        member.last_read_message_id = message.id
        member.last_read_at = message.created_at or now
    await db.commit()
    await db.refresh(member)
    await _broadcast(
        db, workspace_id, conversation_id,
        {
            "type": "read_receipt",
            "action": "updated",
            "conversation_id": str(conversation_id),
            "user_id": str(user.id),
            "message_id": str(message_id) if message_id else None,
            "last_read_at": member.last_read_at.isoformat() if member.last_read_at else None,
        },
    )
    return member


async def unread_count(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, conversation_id: uuid.UUID
) -> int:
    member = await require_conversation_access(db, workspace_id, conversation_id, user)
    member_row = await _get_conversation_member(db, conversation_id, user.id)
    if member_row is None or member_row.last_read_at is None:
        stmt = select(func.count(Message.id)).where(
            Message.conversation_id == conversation_id,
            Message.workspace_id == workspace_id,
            Message.deleted_at.is_(None),
            Message.author_id != user.id,
        )
    else:
        stmt = select(func.count(Message.id)).where(
            Message.conversation_id == conversation_id,
            Message.workspace_id == workspace_id,
            Message.deleted_at.is_(None),
            Message.author_id != user.id,
            Message.created_at > member_row.last_read_at,
        )
    return (await db.execute(stmt)).scalar_one()
