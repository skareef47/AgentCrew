"""Persist the assistant chat per user so it survives a reload.

Revision ID: 0014_assistant_chat
Revises: 0013_doc_scope
"""
from alembic import op
import sqlalchemy as sa

revision = "0014_assistant_chat"
down_revision = "0013_doc_scope"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "assistant_chat_messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("sources", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_assistant_chat_messages_workspace_id", "assistant_chat_messages", ["workspace_id"]
    )
    op.create_index(
        "ix_assistant_chat_messages_user_id", "assistant_chat_messages", ["user_id"]
    )


def downgrade() -> None:
    op.drop_table("assistant_chat_messages")
