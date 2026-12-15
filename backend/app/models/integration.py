"""Phase 7 models: external integration connections and OAuth state.

Provider credentials live only in `encrypted_credentials` — a Fernet
ciphertext produced by app.security.secrets. Nothing in this table is ever
serialized directly to an API response: schemas expose status and metadata,
never tokens.

Integrations are hard-deleted on disconnect rather than soft-deleted, because
the row holds secret material and a lingering ciphertext serves no purpose.
"""
import enum
import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Enum as SAEnum
from sqlalchemy import ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, TimestampMixin, new_uuid


class IntegrationStatus(str, enum.Enum):
    # CONNECTED means a credential was stored and verified by a real probe.
    CONNECTED = "connected"
    # The last real verification attempt failed (expired/revoked token).
    ERROR = "error"
    # The provider explicitly rejected the credential.
    REVOKED = "revoked"


class IntegrationAuthKind(str, enum.Enum):
    OAUTH2 = "oauth2"
    API_KEY = "api_key"


class Integration(Base, TimestampMixin):
    """One workspace connection to one external provider account."""

    __tablename__ = "integrations"
    __table_args__ = (
        UniqueConstraint("workspace_id", "provider", "account_label", name="uq_integration_ws_provider_account"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Registry slug (gmail, github, jira, ...). Validated against the registry.
    provider: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    # Human-readable account identity discovered by a real API call
    # (e.g. GitHub login, Slack team name, Salesforce instance host).
    # Empty only until the first successful verification.
    account_label: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    auth_kind: Mapped[IntegrationAuthKind] = mapped_column(
        SAEnum(IntegrationAuthKind, name="integration_auth_kind"),
        nullable=False,
        default=IntegrationAuthKind.OAUTH2,
    )
    status: Mapped[IntegrationStatus] = mapped_column(
        SAEnum(IntegrationStatus, name="integration_status"),
        nullable=False,
        default=IntegrationStatus.CONNECTED,
        index=True,
    )

    scopes: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    # Non-secret provider settings only (instance_url, cloud_id, team_id, ...).
    config: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)

    # Fernet ciphertext of {access_token, refresh_token, token_type, ...}.
    encrypted_credentials: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # Last 4 characters of the access token, for UI identification only.
    credential_hint: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    credentials_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    connected_by_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    last_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_check_ok: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    last_error: Mapped[str] = mapped_column(Text, nullable=False, default="")


class OAuthState(Base, TimestampMixin):
    """Single-use CSRF/PKCE state for an in-flight OAuth authorization.

    The callback arrives without an Authorization header (it is a browser
    redirect), so this row is what binds the callback to the manager who
    started the flow. Rows are single-use and expire.
    """

    __tablename__ = "integration_oauth_states"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_uuid)
    state: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    provider: Mapped[str] = mapped_column(String(60), nullable=False)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # PKCE verifier, kept server-side; only its S256 challenge is sent out.
    code_verifier: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    redirect_uri: Mapped[str] = mapped_column(String(600), nullable=False, default="")
    # Where to send the browser after a successful connection (may be empty).
    frontend_redirect: Mapped[str] = mapped_column(String(600), nullable=False, default="")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
