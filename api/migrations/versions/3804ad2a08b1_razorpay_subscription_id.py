"""razorpay subscription id

Revision ID: 3804ad2a08b1
Revises: 317adfb68f78
Create Date: 2026-12-26 04:17:48.387931

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "3804ad2a08b1"
down_revision: str | Sequence[str] | None = "317adfb68f78"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("users", sa.Column("razorpay_subscription_id", sa.String(), nullable=True))
    op.create_unique_constraint(
        op.f("users_razorpay_subscription_id_key"), "users", ["razorpay_subscription_id"]
    )
    op.drop_column("users", "stripe_customer_id")


def downgrade() -> None:
    """Downgrade schema."""
    op.add_column("users", sa.Column("stripe_customer_id", sa.String(), nullable=True))
    op.create_unique_constraint(None, "users", ["stripe_customer_id"])
    op.drop_constraint(op.f("users_razorpay_subscription_id_key"), "users", type_="unique")
    op.drop_column("users", "razorpay_subscription_id")
