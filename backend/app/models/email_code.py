"""Email sign-in codes (passwordless login).

A code row lives only until it is verified, replaced by a newer code for the
same email, or expires. Only the SHA-256 hash of the code is stored — never
the plaintext code. Attempt counting gives brute-force protection.
"""
import enum
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum as SAEnum, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, TimestampMixin, new_uuid


class EmailCodePurpose(str, enum.Enum):
    SIGNIN = "signin"


class EmailSignInCode(Base, TimestampMixin):
    __tablename__ = "email_signin_codes"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    email: Mapped[str] = mapped_column(String(320), nullable=False, index=True)
    # SHA-256 hex of the 6-digit code. The plaintext is only ever sent to the
    # email inbox and never persisted.
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    purpose: Mapped[EmailCodePurpose] = mapped_column(
        SAEnum(EmailCodePurpose, name="email_code_purpose"),
        nullable=False,
        default=EmailCodePurpose.SIGNIN,
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Set when the code belonged to an invitation accept flow, so the service
    # can record provenance. Nullable: plain sign-ins have no invite.
    invitation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workspace_invitations.id", ondelete="SET NULL"), nullable=True
    )

    invitation: Mapped["WorkspaceInvitation | None"] = relationship()
