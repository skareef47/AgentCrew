"""Push devices for the mobile approval app (push_devices).

Revision ID: 0017_push_devices
Revises: 0016_agent_schedules
"""
from alembic import op
import sqlalchemy as sa

revision = "0017_push_devices"
down_revision = "0016_agent_schedules"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "push_devices",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.Enum("expo", "fcm", "webhook", name="push_provider"), nullable=False),
        sa.Column("token", sa.String(length=512), nullable=False),
        sa.Column("platform", sa.String(length=20), nullable=False),
        sa.Column("device_name", sa.String(length=120), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider", "token", name="uq_push_device_token"),
    )
    op.create_index("ix_push_devices_workspace_id", "push_devices", ["workspace_id"])
    op.create_index("ix_push_devices_user_id", "push_devices", ["user_id"])
    # Push delivery state for each approval notice.
    op.add_column(
        "automation_approvals",
        sa.Column("push_state", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
    )


def downgrade() -> None:
    op.drop_column("automation_approvals", "push_state")
    op.drop_table("push_devices")
