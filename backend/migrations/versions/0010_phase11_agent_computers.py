"""Phase 11: agent_computers table (one Browser Use cloud browser per agent).

Revision ID: 0010_phase11
Revises: 0009_phase10
"""
from alembic import op
import sqlalchemy as sa

revision = "0010_phase11"
down_revision = "0009_phase10"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_computers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("agent_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.String(length=120), nullable=False),
        sa.Column("cdp_url_encrypted", sa.Text(), nullable=False, server_default=""),
        sa.Column("live_url", sa.String(length=2000), nullable=False, server_default=""),
        sa.Column(
            "status",
            sa.Enum("STARTING", "ACTIVE", "STOPPED", "EXPIRED", "ERROR", name="agent_computer_status"),
            nullable=False,
        ),
        sa.Column("timeout_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=500), nullable=False, server_default=""),
        sa.Column("created_by_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE", name="fk_agent_computers_workspace_id"),
        sa.ForeignKeyConstraint(["agent_id"], ["agents.id"], ondelete="CASCADE", name="fk_agent_computers_agent_id"),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], ondelete="CASCADE", name="fk_agent_computers_created_by_id"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("agent_id", name="uq_agent_computers_agent"),
        sa.UniqueConstraint("session_id", name="uq_agent_computers_session"),
    )
    op.create_index("ix_agent_computers_workspace_id", "agent_computers", ["workspace_id"], unique=False)
    op.create_index("ix_agent_computers_agent_id", "agent_computers", ["agent_id"], unique=False)
    op.create_index("ix_agent_computers_session_id", "agent_computers", ["session_id"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_agent_computers_session_id", table_name="agent_computers")
    op.drop_index("ix_agent_computers_agent_id", table_name="agent_computers")
    op.drop_index("ix_agent_computers_workspace_id", table_name="agent_computers")
    op.drop_table("agent_computers")
