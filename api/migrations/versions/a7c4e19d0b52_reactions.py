"""the owner's choice of reactions, and what a chat was started with

Revision ID: a7c4e19d0b52
Revises: 38e5c9cf2b40
Create Date: 2026-12-26 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a7c4e19d0b52"
down_revision: str | Sequence[str] | None = "38e5c9cf2b40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "assistant_reactions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("moments", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id"),
    )
    op.add_column(
        "assistant_conversations",
        sa.Column("built_with", sa.String(), server_default="", nullable=False),
    )
    op.add_column(
        "assistant_conversations",
        sa.Column("after_update", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("assistant_conversations", "after_update")
    op.drop_column("assistant_conversations", "built_with")
    op.drop_table("assistant_reactions")
