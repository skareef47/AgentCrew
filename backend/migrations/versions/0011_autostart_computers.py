"""Agent computers auto-start: track who started each session.

Revision ID: 0011_autostart
Revises: 0010_phase11
"""
from alembic import op
import sqlalchemy as sa

revision = "0011_autostart"
down_revision = "0010_phase11"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("agent_computers") as batch_op:
        batch_op.add_column(
            sa.Column(
                "started_by",
                sa.String(length=20),
                nullable=False,
                server_default="manager",
            )
        )


def downgrade() -> None:
    with op.batch_alter_table("agent_computers") as batch_op:
        batch_op.drop_column("started_by")
