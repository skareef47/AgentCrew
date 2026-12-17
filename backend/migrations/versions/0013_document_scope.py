"""Brain documents belong to a scope: the general Brain or the assistant's company-policy store.

Revision ID: 0013_doc_scope
Revises: 0012_msg_swarm
"""
from alembic import op
import sqlalchemy as sa

revision = "0013_doc_scope"
down_revision = "0012_msg_swarm"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("documents") as batch_op:
        batch_op.add_column(
            sa.Column("scope", sa.String(length=10), nullable=False, server_default="general")
        )
        batch_op.create_index("ix_documents_scope", ["scope"])


def downgrade() -> None:
    with op.batch_alter_table("documents") as batch_op:
        batch_op.drop_index("ix_documents_scope")
        batch_op.drop_column("scope")
