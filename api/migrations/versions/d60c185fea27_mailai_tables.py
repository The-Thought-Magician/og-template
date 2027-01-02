"""mail and AI calls of the cloud: sent counts, AI counts, operations, and key columns

Revision ID: d60c185fea27
Revises: c5fb074ed916
Create Date: 2027-01-01 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d60c185fea27"
down_revision: str | Sequence[str] | None = "c5fb074ed916"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The keys of the cloud get their mail sender prefix, their AI name prefix and their app user.
    op.add_column("cloud_keys", sa.Column("mail_prefix", sa.String(), nullable=True))
    op.add_column("cloud_keys", sa.Column("ai_prefix", sa.String(), nullable=True))
    op.add_column("cloud_keys", sa.Column("ai_user_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "cloud_keys_ai_user_id_fkey",
        "cloud_keys",
        "users",
        ["ai_user_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_table(
        "cloud_mail_sent",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("key_id", sa.String(), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("message_id", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["key_id"], ["cloud_keys.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_cloud_mail_sent_key_time", "cloud_mail_sent", ["key_id", "sent_at"])
    op.create_table(
        "cloud_ai_uses",
        sa.Column("key_id", sa.String(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("used", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.ForeignKeyConstraint(["key_id"], ["cloud_keys.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("key_id", "day"),
    )
    op.create_table(
        "cloud_mail_operations",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("key_id", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("emails", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("error_code", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(["key_id"], ["cloud_keys.id"], ondelete="CASCADE"),
    )
    op.create_index(
        "ix_cloud_mail_operations_key_time",
        "cloud_mail_operations",
        ["key_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_cloud_mail_operations_key_time", table_name="cloud_mail_operations")
    op.drop_table("cloud_mail_operations")
    op.drop_table("cloud_ai_uses")
    op.drop_index("ix_cloud_mail_sent_key_time", table_name="cloud_mail_sent")
    op.drop_table("cloud_mail_sent")
    op.drop_constraint("cloud_keys_ai_user_id_fkey", "cloud_keys", type_="foreignkey")
    op.drop_column("cloud_keys", "ai_user_id")
    op.drop_column("cloud_keys", "ai_prefix")
    op.drop_column("cloud_keys", "mail_prefix")
