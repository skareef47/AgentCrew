"""Phase 7 schemas: integration catalog, connections, OAuth start.

Security note: no schema here has a field for an access token, refresh token
or ciphertext. `IntegrationOut` is built explicitly from safe columns, so a
future model column cannot leak by accident.
"""
import uuid
from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.models.integration import IntegrationAuthKind, IntegrationStatus


class ProviderOut(BaseModel):
    slug: str
    name: str
    category: str
    description: str
    auth_kind: str
    supports_api_key: bool
    api_key_label: str
    supports_refresh: bool
    scopes: list[str]
    docs_url: str
    configured: bool
    oauth_client_configured: bool
    missing_configuration: list[str]
    redirect_uri: str


class IntegrationOut(BaseModel):
    id: uuid.UUID
    workspace_id: uuid.UUID
    provider: str
    display_name: str
    account_label: str
    auth_kind: IntegrationAuthKind
    status: IntegrationStatus
    scopes: list[str]
    config: dict
    # Last four characters only — identifies a token without revealing it.
    credential_hint: str
    credentials_updated_at: datetime | None
    expires_at: datetime | None
    connected_by_id: uuid.UUID
    last_checked_at: datetime | None
    last_check_ok: bool | None
    last_error: str
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_row(cls, row) -> "IntegrationOut":
        return cls(
            id=row.id,
            workspace_id=row.workspace_id,
            provider=row.provider,
            display_name=row.display_name,
            account_label=row.account_label,
            auth_kind=row.auth_kind,
            status=row.status,
            scopes=list(row.scopes or []),
            config=dict(row.config or {}),
            credential_hint=row.credential_hint or "",
            credentials_updated_at=row.credentials_updated_at,
            expires_at=row.expires_at,
            connected_by_id=row.connected_by_id,
            last_checked_at=row.last_checked_at,
            last_check_ok=row.last_check_ok,
            last_error=row.last_error or "",
            created_at=row.created_at,
            updated_at=row.updated_at,
        )


class OAuthStartOut(BaseModel):
    provider: str
    authorize_url: str
    redirect_uri: str
    state: str
    expires_at: datetime


class OAuthStartIn(BaseModel):
    # Where to send the browser after the callback completes (optional).
    frontend_redirect: str = Field(default="", max_length=600)


class ApiKeyConnectIn(BaseModel):
    token: str = Field(min_length=1, max_length=4096)
    account_label: str = Field(default="", max_length=255)
    config: dict = Field(default_factory=dict)

    @field_validator("token")
    @classmethod
    def _trim(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be empty")
        return value
