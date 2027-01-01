"""each person's own AI limits and AI requests on each day, and the assistant's Google grants

Revision ID: e4daf6b80c35
Revises: d3c9e5a7fb24
Create Date: 2027-01-01

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e4daf6b80c35"
down_revision: str | Sequence[str] | None = "d3c9e5a7fb24"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "ai_limits",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("requests_a_day", sa.Integer(), nullable=True),
        sa.Column("dollars_a_day", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id"),
    )
    op.create_table(
        "ai_person_requests",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("used", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "day"),
    )

    op.create_table(
        "assistant_grants",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("service", sa.String(), nullable=False),
        sa.Column("sealed", sa.String(), nullable=False),
        sa.Column("gone", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "service"),
    )


def downgrade() -> None:
    op.drop_table("assistant_grants")
    op.drop_table("ai_person_requests")
    op.drop_table("ai_limits")
