"""Phase 4 models: conversations (channels/DMs), messages, reactions.

A Conversation is the common container for all multiplayer communication:
kind=channel (group channels), kind=dm (1:1 direct messages) and
kind=group (group DMs). Messages always belong to a conversation, so channel
messages and DM messages share one implementation and one permission model.
"""
import enum
import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, Column, DateTime, Enum as SAEnum
from sqlalchemy import ForeignKey, String, Table, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, TimestampMixin, new_uuid


class ConversationKind(str, enum.Enum):
    CHANNEL = "channel"
    DM = "dm"
    GROUP = "group"


class ChannelVisibility(str, enum.Enum):
    PUBLIC = "public"
    PRIVATE = "private"


class Conversation(Base, TimestampMixin):
    __tablename__ = "conversations"
    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", name="uq_conversation_workspace_slug"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[ConversationKind] = mapped_column(
        SAEnum(ConversationKind, name="conversation_kind"),
        nullable=False,
        default=ConversationKind.CHANNEL,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    # Channels only: URL-friendly name, unique per workspace. Null for DMs.
    slug: Mapped[str | None] = mapped_column(String(120), nullable=True, index=True)
    description: Mapped[str] = mapped_column(String(2000), nullable=False, default="")
    topic: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    visibility: Mapped[ChannelVisibility] = mapped_column(
        SAEnum(ChannelVisibility, name="channel_visibility"),
        nullable=False,
        default=ChannelVisibility.PUBLIC,
    )
    created_by_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    members: Mapped[list["ConversationMember"]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan", lazy="selectin"
    )
    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan", lazy="selectin"
    )


class ConversationMember(Base, TimestampMixin):
    """Participant of a conversation. role is conversation-level (admin/member),
    independent of the workspace Manager/Member role."""

    __tablename__ = "conversation_members"
    __table_args__ = (
        UniqueConstraint("conversation_id", "user_id", name="uq_conversation_member_user"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False, default="member")
    last_read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_read_message_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    muted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    conversation: Mapped[Conversation] = relationship(back_populates="members")


class Message(Base, TimestampMixin):
    __tablename__ = "messages"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    author_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    body: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Thread reply: parent message in the same conversation. Null = top-level.
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), nullable=True, index=True
    )
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pinned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pinned_by_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Attachment metadata only ({url, name, mime_type, size}); real file
    # storage arrives with Phase 6.
    attachments: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    # User ids mentioned in this message, for notification fan-out.
    mentions: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    # The team (swarm) run that wrote this message, when it was a team's final
    # answer: the reply is the team's, not the lead agent's alone, so the UI
    # attributes it to the Team instead of one member.
    swarm_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("swarm_runs.id", ondelete="SET NULL"), nullable=True
    )
    voice_duration_seconds: Mapped[int | None] = mapped_column(nullable=True)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")
    reactions: Mapped[list["MessageReaction"]] = relationship(
        back_populates="message", cascade="all, delete-orphan", lazy="selectin"
    )
    replies: Mapped[list["Message"]] = relationship(
        back_populates="parent", cascade="all, delete-orphan", lazy="selectin"
    )
    parent: Mapped["Message | None"] = relationship(back_populates="replies", remote_side=[id])


class MessageReaction(Base, TimestampMixin):
    __tablename__ = "message_reactions"
    __table_args__ = (
        UniqueConstraint("message_id", "user_id", "emoji", name="uq_reaction_message_user_emoji"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    emoji: Mapped[str] = mapped_column(String(32), nullable=False)

    message: Mapped[Message] = relationship(back_populates="reactions")


# Kept for explicit re-export symmetry with Phase 3's task_labels table.
message_reactions_table = MessageReaction.__table__
