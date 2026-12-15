"""phase 8: analytics snapshots - recorded metric recomputations for trends

Revision ID: 0007_phase8
Revises: 0006_phase7
Create Date: 2026-12-14
"""
from alembic import op
import sqlalchemy as sa

revision = "0007_phase8"
down_revision = "0006_phase7"
branch_labels = None
depends_on = None

snapshot_period = sa.Enum("daily", "manual", name="analytics_snapshot_period")


def upgrade() -> None:
    snapshot_period.create(op.get_bind(), checkfirst=True)

    op.create_table(
        "analytics_snapshots",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("period", snapshot_period, nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("metrics", sa.JSON(), nullable=False),
        sa.Column("generated_by_id", sa.Uuid(), nullable=True),
        sa.Column("schema_version", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["generated_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "workspace_id", "period", "period_start", name="uq_snapshot_workspace_period_start"
        ),
    )
    op.create_index("ix_analytics_snapshots_workspace_id", "analytics_snapshots", ["workspace_id"])
    op.create_index("ix_analytics_snapshots_period", "analytics_snapshots", ["period"])
    op.create_index("ix_analytics_snapshots_period_start", "analytics_snapshots", ["period_start"])


def downgrade() -> None:
    op.drop_table("analytics_snapshots")
    snapshot_period.drop(op.get_bind(), checkfirst=True)
