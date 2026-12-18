"""Recurring agent runs (agent_schedules).

A schedule fires a real AgentRun on an interval, e.g. "summarise my meetings
into #standup every hour". The meeting_notes kind first reads the calendar
window, so the agent summarises REAL events; if the calendar is not connected
the run is skipped with the reason recorded instead of inventing meetings.

Revision ID: 0016_agent_schedules
Revises: 0015_run_handoff
"""
from alembic import op
import sqlalchemy as sa

revision = "0016_agent_schedules"
down_revision = "0015_run_handoff"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_schedules",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("agent_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("kind", sa.String(length=30), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column("interval_seconds", sa.Integer(), nullable=False),
        sa.Column("window_hours_before", sa.Integer(), nullable=False),
        sa.Column("window_hours_after", sa.Integer(), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_run_id", sa.Uuid(), nullable=True),
        sa.Column("created_by_id", sa.Uuid(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["agent_id"], ["agents.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_agent_schedules_workspace_id", "agent_schedules", ["workspace_id"])
    op.create_index("ix_agent_schedules_agent_id", "agent_schedules", ["agent_id"])
    op.create_index("ix_agent_schedules_conversation_id", "agent_schedules", ["conversation_id"])
    op.create_index("ix_agent_schedules_created_by_id", "agent_schedules", ["created_by_id"])


def downgrade() -> None:
    op.drop_table("agent_schedules")
