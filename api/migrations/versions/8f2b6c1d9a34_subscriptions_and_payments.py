"""subscriptions and payments tables, for any payment platform

Revision ID: 8f2b6c1d9a34
Revises: c41e9a7d2b60
Create Date: 2026-12-26 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "8f2b6c1d9a34"
down_revision: str | Sequence[str] | None = "c41e9a7d2b60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "subscriptions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("external_id", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider", "external_id"),
    )
    op.create_index(op.f("ix_subscriptions_user_id"), "subscriptions", ["user_id"])
    op.create_index(
        "ix_subscriptions_one_live_per_user",
        "subscriptions",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('open', 'active')"),
    )
    op.create_table(
        "payments",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("external_id", sa.String(), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("refunded_amount", sa.BigInteger(), server_default="0", nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider", "external_id"),
    )
    op.create_index(op.f("ix_payments_user_id"), "payments", ["user_id"])
    # The status is only a starting point. It is read from Razorpay before it is relied on.
    op.execute(
        "INSERT INTO subscriptions (id, user_id, provider, external_id, status) "
        "SELECT gen_random_uuid(), id, 'razorpay', razorpay_subscription_id, "
        "CASE WHEN plan = 'pro' THEN 'active' ELSE 'open' END "
        "FROM users WHERE razorpay_subscription_id IS NOT NULL"
    )
    op.drop_constraint(op.f("users_razorpay_subscription_id_key"), "users", type_="unique")
    op.drop_column("users", "razorpay_subscription_id")


def downgrade() -> None:
    """Downgrade schema. Other platforms' subscriptions and all one-time payments are lost."""
    op.add_column("users", sa.Column("razorpay_subscription_id", sa.String(), nullable=True))
    op.create_unique_constraint(
        op.f("users_razorpay_subscription_id_key"), "users", ["razorpay_subscription_id"]
    )
    # One per user: the one that has not ended, otherwise the newest.
    op.execute(
        "UPDATE users SET razorpay_subscription_id = chosen.external_id FROM ("
        "SELECT DISTINCT ON (user_id) user_id, external_id FROM subscriptions "
        "WHERE provider = 'razorpay' "
        "ORDER BY user_id, status = 'ended', created_at DESC"
        ") AS chosen WHERE users.id = chosen.user_id"
    )
    op.drop_table("payments")
    op.drop_table("subscriptions")
