"""Cron mode for agent schedules.

Adds cron_expression, timezone_name and an optional hour window to
agent_schedules. Existing rows keep interval mode (cron_expression = '').

Revision ID: 0018_schedule_cron
Revises: 0017_push_devices
"""
from alembic import op
import sqlalchemy as sa

revision = "0018_schedule_cron"
down_revision = "0017_push_devices"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "agent_schedules",
        sa.Column("cron_expression", sa.String(length=100), nullable=False, server_default=""),
    )
    op.add_column(
        "agent_schedules",
        sa.Column("timezone_name", sa.String(length=60), nullable=False, server_default=""),
    )
    op.add_column("agent_schedules", sa.Column("window_start_hour", sa.Integer(), nullable=True))
    op.add_column("agent_schedules", sa.Column("window_end_hour", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("agent_schedules", "window_end_hour")
    op.drop_column("agent_schedules", "window_start_hour")
    op.drop_column("agent_schedules", "timezone_name")
    op.drop_column("agent_schedules", "cron_expression")
