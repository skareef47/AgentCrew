"""phase 9: automations - rules, executions, approvals

Revision ID: 0008_phase9
Revises: 0007_phase8
Create Date: 2026-12-14
"""
from alembic import op
import sqlalchemy as sa

revision = "0008_phase9"
down_revision = "0007_phase8"
branch_labels = None
depends_on = None

automation_trigger = sa.Enum(
    "task.status_changed", "task.created", "task.updated", "message.posted",
    "agent.run.succeeded", "agent.run.failed", "document.ready", "document.failed",
    "schedule", "manual",
    name="automation_trigger",
)
execution_status = sa.Enum(
    "queued", "running", "succeeded", "failed", "skipped", "blocked_loop",
    "awaiting_approval", "rejected", "cancelled",
    name="automation_execution_status",
)
approval_status = sa.Enum(
    "pending", "approved", "rejected", "expired", name="automation_approval_status"
)


def upgrade() -> None:
    automation_trigger.create(op.get_bind(), checkfirst=True)
    execution_status.create(op.get_bind(), checkfirst=True)
    approval_status.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "automations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.String(length=1000), nullable=False),
        sa.Column("trigger", automation_trigger, nullable=False),
        sa.Column("condition", sa.JSON(), nullable=False),
        sa.Column("actions", sa.JSON(), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("requires_approval", sa.Boolean(), nullable=False),
        sa.Column("max_retries", sa.Integer(), nullable=False),
        sa.Column("schedule_config", sa.JSON(), nullable=False),
        sa.Column("created_by_id", sa.Uuid(), nullable=False),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_automations_workspace_id", "automations", ["workspace_id"])
    op.create_index("ix_automations_trigger", "automations", ["trigger"])
    op.create_index("ix_automations_created_by_id", "automations", ["created_by_id"])

    op.create_table(
        "automation_executions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("automation_id", sa.Uuid(), nullable=False),
        sa.Column("status", execution_status, nullable=False),
        sa.Column("trigger_event", sa.String(length=80), nullable=False),
        sa.Column("event", sa.JSON(), nullable=False),
        sa.Column("condition_result", sa.Boolean(), nullable=True),
        sa.Column("condition_reason", sa.String(length=500), nullable=False),
        sa.Column("steps", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column("depth", sa.Integer(), nullable=False),
        sa.Column("caused_by_execution_id", sa.Uuid(), nullable=True),
        sa.Column("executed_by_id", sa.Uuid(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["automation_id"], ["automations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["caused_by_execution_id"], ["automation_executions.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["executed_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_automation_executions_workspace_id", "automation_executions", ["workspace_id"])
    op.create_index("ix_automation_executions_automation_id", "automation_executions", ["automation_id"])
    op.create_index("ix_automation_executions_status", "automation_executions", ["status"])
    op.create_index("ix_automation_executions_depth", "automation_executions", ["depth"])
    op.create_index(
        "ix_automation_executions_caused_by_execution_id", "automation_executions",
        ["caused_by_execution_id"],
    )
    op.create_index("ix_automation_executions_executed_by_id", "automation_executions", ["executed_by_id"])

    op.create_table(
        "automation_approvals",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("execution_id", sa.Uuid(), nullable=False),
        sa.Column("step_index", sa.Integer(), nullable=False),
        sa.Column("status", approval_status, nullable=False),
        sa.Column("summary", sa.String(length=1000), nullable=False),
        sa.Column("requested_by_id", sa.Uuid(), nullable=False),
        sa.Column("decided_by_id", sa.Uuid(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision_note", sa.String(length=1000), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["execution_id"], ["automation_executions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requested_by_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["decided_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_automation_approvals_workspace_id", "automation_approvals", ["workspace_id"])
    op.create_index("ix_automation_approvals_execution_id", "automation_approvals", ["execution_id"])
    op.create_index("ix_automation_approvals_status", "automation_approvals", ["status"])
    op.create_index("ix_automation_approvals_requested_by_id", "automation_approvals", ["requested_by_id"])


def downgrade() -> None:
    op.drop_table("automation_approvals")
    op.drop_table("automation_executions")
    op.drop_table("automations")
    approval_status.drop(op.get_bind(), checkfirst=True)
    execution_status.drop(op.get_bind(), checkfirst=True)
    automation_trigger.drop(op.get_bind(), checkfirst=True)
