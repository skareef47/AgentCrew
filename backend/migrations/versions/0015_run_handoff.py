"""Record agent-to-agent handoffs on the run that made them.

The handoff tool already creates a real run for the target agent; this stores
who took the work over and why on the source run, so the handoff UI can show
it (live and after a reload).

Revision ID: 0015_run_handoff
Revises: 0014_assistant_chat
"""
from alembic import op
import sqlalchemy as sa

revision = "0015_run_handoff"
down_revision = "0014_assistant_chat"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_runs", sa.Column("handoff", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("agent_runs") as batch:
        batch.drop_column("handoff")
