"""Phase 11: one cloud computer (Browser Use session) per agent.

Each row is one provisioned Browser Use cloud browser owned by a single
agent in a workspace. The CDP URL returned by the provider carries the
account credential in its path, so it is stored Fernet-encrypted (same
pattern as Phase 7 integration secrets) and NEVER returned by the API —
only a live preview URL and redacted metadata are exposed.
"""
import enum
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum as SAEnum, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, TimestampMixin, new_uuid


class AgentComputerStatus(str, enum.Enum):
    STARTING = "starting"
    ACTIVE = "active"
    STOPPED = "stopped"
    EXPIRED = "expired"
    ERROR = "error"


class AgentComputer(Base, TimestampMixin):
    __tablename__ = "agent_computers"
    __table_args__ = (
        UniqueConstraint("agent_id", name="uq_agent_computers_agent"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    agent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Provider session id (Browser Use session id). Not a secret.
    session_id: Mapped[str] = mapped_column(String(120), nullable=False, unique=True, index=True)
    # Fernet-encrypted CDP URL (contains the provider credential). Server-side only.
    cdp_url_encrypted: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Live view URL the owner can watch in an iframe (no credential in path).
    live_url: Mapped[str] = mapped_column(String(2000), nullable=False, default="")
    status: Mapped[AgentComputerStatus] = mapped_column(
        SAEnum(AgentComputerStatus, native_enum=False, length=20),
        nullable=False,
        default=AgentComputerStatus.STARTING,
    )
    timeout_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    # Who started the current session: "manager" (panel Allow) or "agent"
    # (auto-started by a browser tool). Auto-started computers are stopped
    # when the agent run ends; Manager-started ones stay up.
    started_by: Mapped[str] = mapped_column(String(20), nullable=False, default="manager")
    created_by_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )

    agent: Mapped["Agent"] = relationship()  # noqa: F821
