"""Team replies: messages carry the swarm run that wrote them.

Revision ID: 0012_msg_swarm
Revises: 0011_autostart
"""
from alembic import op
import sqlalchemy as sa

revision = "0012_msg_swarm"
down_revision = "0011_autostart"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("messages") as batch_op:
        batch_op.add_column(sa.Column("swarm_run_id", sa.Uuid(), nullable=True))
        batch_op.create_foreign_key(
            "fk_messages_swarm_run_id", "swarm_runs", ["swarm_run_id"], ["id"], ondelete="SET NULL"
        )


def downgrade() -> None:
    with op.batch_alter_table("messages") as batch_op:
        batch_op.drop_constraint("fk_messages_swarm_run_id", type_="foreignkey")
        batch_op.drop_column("swarm_run_id")
