import re
import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.workspace import WorkspaceRole

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,58}[a-z0-9]$|^[a-z0-9]$")


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    return slug[:60] or "workspace"


class WorkspaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    slug: str | None = Field(default=None, max_length=60)
    description: str = Field(default="", max_length=500)

    @field_validator("slug", mode="before")
    @classmethod
    def _slug_or_none(cls, v):
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return slugify(str(v))

    @field_validator("name")
    @classmethod
    def _name_trim(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("name must not be empty")
        return v


class WorkspaceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=500)
    settings: dict | None = None


class WorkspaceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    description: str
    settings: dict
    owner_id: uuid.UUID
    created_at: datetime
    updated_at: datetime


class MemberOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    user_id: uuid.UUID
    # Identity fields joined from the users row so clients can label people
    # without a second lookup. Display-only; never secrets.
    display_name: str = ""
    email: str | None = None
    role: WorkspaceRole
    preferences: dict
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_member(cls, member) -> "MemberOut":
        user = getattr(member, "user", None)
        return cls(
            id=member.id,
            workspace_id=member.workspace_id,
            user_id=member.user_id,
            display_name=(getattr(user, "display_name", "") or "") if user else "",
            email=getattr(user, "email", None) if user else None,
            role=member.role,
            preferences=member.preferences or {},
            created_at=member.created_at,
            updated_at=member.updated_at,
        )


class MemberRoleUpdate(BaseModel):
    role: WorkspaceRole


class MemberPreferencesUpdate(BaseModel):
    preferences: dict


class InvitationCreate(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    role: WorkspaceRole = WorkspaceRole.MEMBER

    @field_validator("email")
    @classmethod
    def _email_normalize(cls, v: str) -> str:
        v = v.strip().lower()
        if "@" not in v:
            raise ValueError("invalid email")
        return v


class InvitationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    email: str
    role: WorkspaceRole
    accepted_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class InvitationAccept(BaseModel):
    token: str = Field(min_length=8)


class InvitationCreatedOut(InvitationOut):
    """Returned only from the create endpoint, so the Manager can share the
    accept token with the invitee. List/get responses never include it."""

    token: str


class ActivityOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    actor_id: uuid.UUID
    action: str
    target_type: str
    target_id: str
    created_at: datetime


class SwitchWorkspaceOut(BaseModel):
    workspace: WorkspaceOut
    role: WorkspaceRole
    membership_id: uuid.UUID
