"""the topics, feeds, subscriptions and pushes of the new cloud services

Revision ID: 7e3b9a2d0c14
Revises: c4a1f0d83e27
Create Date: 2027-01-01

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "7e3b9a2d0c14"
down_revision: str | Sequence[str] | None = "c4a1f0d83e27"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_EMPTY = sa.text("'{}'::jsonb")


def _json() -> postgresql.JSONB:
    return postgresql.JSONB(astext_type=sa.Text())


def _times() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "cloud_topics",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("cloud", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), server_default=sa.text("''"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("settings", _json(), server_default=JSON_EMPTY, nullable=False),
        *_times(),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("cloud", "scope", "name"),
    )
    op.create_table(
        "cloud_feeds",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("cloud", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), server_default=sa.text("''"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("topic_id", sa.BigInteger(), nullable=True),
        sa.Column("settings", _json(), server_default=JSON_EMPTY, nullable=False),
        sa.Column("state", sa.String(), server_default=sa.text("'active'"), nullable=False),
        *_times(),
        sa.ForeignKeyConstraint(["topic_id"], ["cloud_topics.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("cloud", "scope", "name"),
    )
    op.create_table(
        "cloud_feed_messages",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("feed_id", sa.BigInteger(), nullable=False),
        sa.Column("message_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("body", sa.LargeBinary(), nullable=False),
        sa.Column("attributes", _json(), server_default=JSON_EMPTY, nullable=False),
        sa.Column("order_key", sa.String(), nullable=True),
        sa.Column("channel", sa.String(), nullable=True),
        sa.Column("dedup_id", sa.String(), nullable=True),
        sa.Column("visible_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("receipt", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "sent_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("settings", _json(), server_default=JSON_EMPTY, nullable=False),
        sa.ForeignKeyConstraint(["feed_id"], ["cloud_feeds.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_cloud_feed_messages_ready", "cloud_feed_messages", ["feed_id", "visible_at", "id"]
    )
    op.create_index(
        "ix_cloud_feed_messages_key", "cloud_feed_messages", ["feed_id", "order_key", "id"]
    )
    op.create_index("ix_cloud_feed_messages_receipt", "cloud_feed_messages", ["receipt"])
    op.create_table(
        "cloud_subscriptions",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("cloud", sa.String(), nullable=False),
        sa.Column("topic_id", sa.BigInteger(), nullable=False),
        sa.Column("protocol", sa.String(), nullable=False),
        sa.Column("endpoint", sa.String(), nullable=False),
        sa.Column("state", sa.String(), server_default=sa.text("'pending'"), nullable=False),
        sa.Column("token", sa.String(), nullable=True),
        sa.Column("token_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("settings", _json(), server_default=JSON_EMPTY, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["topic_id"], ["cloud_topics.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_cloud_subscriptions_topic_id", "cloud_subscriptions", ["topic_id"])
    op.create_table(
        "cloud_pushes",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("cloud", sa.String(), nullable=False),
        sa.Column("subscription_id", sa.BigInteger(), nullable=True),
        sa.Column("feed_id", sa.BigInteger(), nullable=True),
        sa.Column("request", _json(), server_default=JSON_EMPTY, nullable=False),
        sa.Column("body", sa.LargeBinary(), nullable=False),
        sa.Column("settings", _json(), server_default=JSON_EMPTY, nullable=False),
        sa.Column("next_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("first_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("state", sa.String(), server_default=sa.text("'waiting'"), nullable=False),
        sa.Column("last_status", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["subscription_id"], ["cloud_subscriptions.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["feed_id"], ["cloud_feeds.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_cloud_pushes_due", "cloud_pushes", ["state", "next_at"])
    op.create_table(
        "cloud_work_requests",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), server_default=sa.text("''"), nullable=False),
        sa.Column("operation", sa.String(), nullable=False),
        sa.Column("compartment_id", sa.String(), nullable=True),
        sa.Column("resources", _json(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("logs", _json(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("cloud_work_requests")
    op.drop_index("ix_cloud_pushes_due", table_name="cloud_pushes")
    op.drop_table("cloud_pushes")
    op.drop_index("ix_cloud_subscriptions_topic_id", table_name="cloud_subscriptions")
    op.drop_table("cloud_subscriptions")
    op.drop_index("ix_cloud_feed_messages_receipt", table_name="cloud_feed_messages")
    op.drop_index("ix_cloud_feed_messages_key", table_name="cloud_feed_messages")
    op.drop_index("ix_cloud_feed_messages_ready", table_name="cloud_feed_messages")
    op.drop_table("cloud_feed_messages")
    op.drop_table("cloud_feeds")
    op.drop_table("cloud_topics")
