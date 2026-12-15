"""phase 7: external integrations - encrypted connections and OAuth state

Revision ID: 0006_phase7
Revises: 0005_phase6
Create Date: 2026-12-14
"""
from alembic import op
import sqlalchemy as sa

revision = "0006_phase7"
down_revision = "0005_phase6"
branch_labels = None
depends_on = None

integration_status = sa.Enum("connected", "error", "revoked", name="integration_status")
integration_auth_kind = sa.Enum("oauth2", "api_key", name="integration_auth_kind")


def upgrade() -> None:
    integration_status.create(op.get_bind(), checkfirst=True)
    integration_auth_kind.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "integrations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(length=60), nullable=False),
        sa.Column("display_name", sa.String(length=200), nullable=False),
        sa.Column("account_label", sa.String(length=255), nullable=False),
        sa.Column("auth_kind", integration_auth_kind, nullable=False),
        sa.Column("status", integration_status, nullable=False),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("encrypted_credentials", sa.Text(), nullable=False),
        sa.Column("credential_hint", sa.String(length=16), nullable=False),
        sa.Column("credentials_updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("connected_by_id", sa.Uuid(), nullable=False),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_check_ok", sa.Boolean(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["connected_by_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "workspace_id", "provider", "account_label", name="uq_integration_ws_provider_account"
        ),
    )
    op.create_index("ix_integrations_workspace_id", "integrations", ["workspace_id"])
    op.create_index("ix_integrations_provider", "integrations", ["provider"])
    op.create_index("ix_integrations_status", "integrations", ["status"])
    op.create_index("ix_integrations_connected_by_id", "integrations", ["connected_by_id"])

    op.create_table(
        "integration_oauth_states",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.String(length=128), nullable=False),
        sa.Column("provider", sa.String(length=60), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("code_verifier", sa.String(length=128), nullable=False),
        sa.Column("redirect_uri", sa.String(length=600), nullable=False),
        sa.Column("frontend_redirect", sa.String(length=600), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_integration_oauth_states_state", "integration_oauth_states", ["state"], unique=True)
    op.create_index("ix_integration_oauth_states_workspace_id", "integration_oauth_states", ["workspace_id"])
    op.create_index("ix_integration_oauth_states_user_id", "integration_oauth_states", ["user_id"])


def downgrade() -> None:
    op.drop_table("integration_oauth_states")
    op.drop_table("integrations")
    integration_auth_kind.drop(op.get_bind(), checkfirst=True)
    integration_status.drop(op.get_bind(), checkfirst=True)
