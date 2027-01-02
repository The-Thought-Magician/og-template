"""the sender of the new cloud services: kept acknowledged messages and duplicate records

Revision ID: b5e27d91c4a3
Revises: 7e3b9a2d0c14
Create Date: 2027-01-01

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b5e27d91c4a3"
down_revision: str | Sequence[str] | None = "7e3b9a2d0c14"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "cloud_feed_messages",
        sa.Column("acked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "cloud_duplicates",
        sa.Column("cloud", sa.String(), nullable=False),
        sa.Column("owner", sa.String(), nullable=False),
        sa.Column("dedup_id", sa.String(), nullable=False),
        sa.Column("until", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("cloud", "owner", "dedup_id"),
    )
    op.create_index("ix_cloud_duplicates_until", "cloud_duplicates", ["until"])


def downgrade() -> None:
    op.drop_index("ix_cloud_duplicates_until", table_name="cloud_duplicates")
    op.drop_table("cloud_duplicates")
    op.drop_column("cloud_feed_messages", "acked_at")
