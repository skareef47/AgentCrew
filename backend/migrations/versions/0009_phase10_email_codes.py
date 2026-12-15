"""Phase 10: email sign-in codes table.

Revision ID: 0009_phase10
Revises: 0008_phase9
"""
from alembic import op
import sqlalchemy as sa

revision = "0009_phase10"
down_revision = "0008_phase9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # SQLite cannot ALTER ADD CONSTRAINT, so the FK is declared inline.
    op.create_table(
        "email_signin_codes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "purpose",
            sa.Enum("SIGNIN", name="email_code_purpose"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("invitation_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["invitation_id"],
            ["workspace_invitations.id"],
            name="fk_email_signin_codes_invitation_id",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_email_signin_codes_email", "email_signin_codes", ["email"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_email_signin_codes_email", table_name="email_signin_codes")
    op.drop_table("email_signin_codes")
