"""Phase 4 schemas: channels, conversations (DM/group), messages, reactions."""
import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.communication import ChannelVisibility, ConversationKind


class ChannelCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    slug: str | None = Field(default=None, max_length=120)
    description: str = Field(default="", max_length=2000)
    topic: str = Field(default="", max_length=500)
    visibility: ChannelVisibility = ChannelVisibility.PUBLIC
    member_ids: list[uuid.UUID] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _trim(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("name must not be empty")
        return v


class ChannelUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    topic: str | None = Field(default=None, max_length=500)
    visibility: ChannelVisibility | None = None


class ConversationMemberOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    conversation_id: uuid.UUID
    user_id: uuid.UUID
    role: str
    last_read_at: datetime | None
    last_read_message_id: uuid.UUID | None
    archived_at: datetime | None
    muted: bool
    created_at: datetime
    updated_at: datetime


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    kind: ConversationKind
    name: str
    slug: str | None
    description: str
    topic: str
    visibility: ChannelVisibility
    created_by_id: uuid.UUID
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime
    member_ids: list[uuid.UUID] = Field(default_factory=list)


class DMCreate(BaseModel):
    """Create (or fetch existing) a 1:1 DM with another workspace member."""

    user_id: uuid.UUID


class GroupCreate(BaseModel):
    """Create a group DM with two or more other workspace members."""

    name: str = Field(default="", max_length=200)
    member_ids: list[uuid.UUID] = Field(default_factory=list)

    @field_validator("member_ids")
    @classmethod
    def _dedupe(cls, v: list[uuid.UUID]) -> list[uuid.UUID]:
        seen: set[uuid.UUID] = set()
        out: list[uuid.UUID] = []
        for item in v:
            if item not in seen:
                seen.add(item)
                out.append(item)
        return out


class MemberAdd(BaseModel):
    user_ids: list[uuid.UUID] = Field(default_factory=list)


class MessageCreate(BaseModel):
    body: str = Field(default="", max_length=20000)
    parent_id: uuid.UUID | None = None
    attachments: list[dict] = Field(default_factory=list)
    mention_user_ids: list[uuid.UUID] = Field(default_factory=list)
    voice_duration_seconds: int | None = None
    # "@everyone" target chosen in the composer: people (notify members),
    # agents (run every linked agent), or both. None = plain message.
    everyone_scope: str | None = Field(default=None, pattern="^(people|agents|both)$")

    @field_validator("body")
    @classmethod
    def _trim(cls, v: str) -> str:
        return v.strip()


class MessageUpdate(BaseModel):
    body: str = Field(min_length=1, max_length=20000)


class ReactionCreate(BaseModel):
    emoji: str = Field(min_length=1, max_length=32)


class ReactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    message_id: uuid.UUID
    user_id: uuid.UUID
    emoji: str
    created_at: datetime


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    conversation_id: uuid.UUID
    author_id: uuid.UUID
    body: str
    parent_id: uuid.UUID | None
    edited_at: datetime | None
    pinned_at: datetime | None
    pinned_by_id: uuid.UUID | None
    attachments: list
    mentions: list
    swarm_run_id: uuid.UUID | None = None
    voice_duration_seconds: int | None
    created_at: datetime
    updated_at: datetime
    reply_count: int = 0
    reactions: list[ReactionOut] = Field(default_factory=list)


class ReadReceiptUpdate(BaseModel):
    message_id: uuid.UUID | None = None
