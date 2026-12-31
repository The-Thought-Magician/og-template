"""ai_requests: the AI requests a day, per team and per person outside any team

Revision ID: b3e8d5a0c716
Revises: e4a9c1d07b25
Create Date: 2026-12-31

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b3e8d5a0c716"
down_revision: str | Sequence[str] | None = "e4a9c1d07b25"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ai_requests",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("team_id", sa.UUID(), nullable=True),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("used", sa.Integer(), nullable=False),
        sa.CheckConstraint("(team_id IS NULL) <> (user_id IS NULL)", name="one_scope"),
        sa.ForeignKeyConstraint(["team_id"], ["teams.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_ai_requests_team_day",
        "ai_requests",
        ["team_id", "day"],
        unique=True,
        postgresql_where=sa.text("team_id IS NOT NULL"),
    )
    op.create_index(
        "ix_ai_requests_user_day",
        "ai_requests",
        ["user_id", "day"],
        unique=True,
        postgresql_where=sa.text("team_id IS NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_ai_requests_user_day",
        table_name="ai_requests",
        postgresql_where=sa.text("team_id IS NULL"),
    )
    op.drop_index(
        "ix_ai_requests_team_day",
        table_name="ai_requests",
        postgresql_where=sa.text("team_id IS NOT NULL"),
    )
    op.drop_table("ai_requests")
