"""the messages of the Service Bus: the session of a message, and the sessions' locks and state

Revision ID: c8f40b6e2d15
Revises: b5e27d91c4a3
Create Date: 2027-01-01

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c8f40b6e2d15"
down_revision: str | Sequence[str] | None = "b5e27d91c4a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("cloud_feed_messages", sa.Column("session_id", sa.String(), nullable=True))
    op.create_index(
        "ix_cloud_feed_messages_session",
        "cloud_feed_messages",
        ["feed_id", "session_id", "id"],
    )
    op.create_table(
        "cloud_bus_sessions",
        sa.Column("feed_id", sa.BigInteger(), nullable=False),
        sa.Column("session_id", sa.String(), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lock_token", sa.Uuid(), nullable=True),
        sa.Column("state", sa.LargeBinary(), nullable=True),
        sa.Column("state_changed", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["feed_id"], ["cloud_feeds.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("feed_id", "session_id"),
    )


def downgrade() -> None:
    op.drop_table("cloud_bus_sessions")
    op.drop_index("ix_cloud_feed_messages_session", table_name="cloud_feed_messages")
    op.drop_column("cloud_feed_messages", "session_id")
