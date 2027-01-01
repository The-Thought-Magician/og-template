"""money: ledgers, categories, entries, shares, budgets, repeats and settlements

Revision ID: b1a7c3e5d902
Revises: a3e9d2b7c4f1
Create Date: 2027-01-01

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b1a7c3e5d902"
down_revision: str | Sequence[str] | None = "a3e9d2b7c4f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "money_ledgers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("made_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["made_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["team_id"], ["teams.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_money_ledgers_team_id"), "money_ledgers", ["team_id"])
    op.create_table(
        "money_categories",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("ledger_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("colour", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["ledger_id"], ["money_ledgers.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_money_categories_ledger_id"), "money_categories", ["ledger_id"])
    op.create_index(
        "ux_money_categories_title",
        "money_categories",
        ["ledger_id", sa.text("lower(title)")],
        unique=True,
    )
    op.create_table(
        "money_repeats",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("ledger_id", sa.Uuid(), nullable=False),
        sa.Column("every", sa.String(), nullable=False),
        sa.Column("from_day", sa.Date(), nullable=False),
        sa.Column("until_day", sa.Date(), nullable=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("category_id", sa.Uuid(), nullable=False),
        sa.Column("what", sa.String(), nullable=False),
        sa.Column("note", sa.String(), nullable=True),
        sa.Column("paid_by", sa.Uuid(), nullable=True),
        sa.Column("made_by", sa.Uuid(), nullable=True),
        sa.Column("split", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("every IN ('week', 'month', 'year')", name="ck_money_repeats_every"),
        sa.CheckConstraint("amount > 0", name="ck_money_repeats_amount"),
        sa.ForeignKeyConstraint(["category_id"], ["money_categories.id"]),
        sa.ForeignKeyConstraint(["ledger_id"], ["money_ledgers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["made_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["paid_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_money_repeats_ledger_id"), "money_repeats", ["ledger_id"])
    op.create_table(
        "money_repeat_made",
        sa.Column("repeat_id", sa.Uuid(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(["repeat_id"], ["money_repeats.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("repeat_id", "day"),
    )
    op.create_table(
        "money_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("ledger_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("category_id", sa.Uuid(), nullable=False),
        sa.Column("what", sa.String(), nullable=False),
        sa.Column("note", sa.String(), nullable=True),
        sa.Column("paid_by", sa.Uuid(), nullable=True),
        sa.Column("made_by", sa.Uuid(), nullable=True),
        sa.Column("receipt_file_id", sa.Uuid(), nullable=True),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("repeat_id", sa.Uuid(), nullable=True),
        sa.Column("state", sa.String(), server_default=sa.text("'ok'"), nullable=False),
        sa.Column("claimed_by", sa.Uuid(), nullable=True),
        sa.Column("claim_reason", sa.String(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("amount > 0", name="ck_money_entries_amount"),
        sa.CheckConstraint("kind IN ('spending', 'income')", name="ck_money_entries_kind"),
        sa.CheckConstraint(
            "state IN ('ok', 'waiting', 'approved', 'refused', 'paid')",
            name="ck_money_entries_state",
        ),
        sa.CheckConstraint("source IN ('hand', 'csv', 'repeat')", name="ck_money_entries_source"),
        sa.ForeignKeyConstraint(["category_id"], ["money_categories.id"]),
        sa.ForeignKeyConstraint(["claimed_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["ledger_id"], ["money_ledgers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["made_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["paid_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["receipt_file_id"], ["files.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["repeat_id"], ["money_repeats.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_money_entries_category_id"), "money_entries", ["category_id"])
    op.create_index(
        "ix_money_entries_ledger_day", "money_entries", ["ledger_id", "day"], unique=False
    )
    op.create_table(
        "money_shares",
        sa.Column("entry_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("amount >= 0", name="ck_money_shares_amount"),
        sa.ForeignKeyConstraint(["entry_id"], ["money_entries.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("entry_id", "position"),
    )
    op.create_index(op.f("ix_money_shares_user_id"), "money_shares", ["user_id"])
    op.create_table(
        "money_budgets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("ledger_id", sa.Uuid(), nullable=False),
        sa.Column("category_id", sa.Uuid(), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("carry_over", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.CheckConstraint("amount >= 0", name="ck_money_budgets_amount"),
        sa.ForeignKeyConstraint(["category_id"], ["money_categories.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["ledger_id"], ["money_ledgers.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("ledger_id", "category_id", "month", name="ux_money_budgets_month"),
    )
    op.create_index(op.f("ix_money_budgets_category_id"), "money_budgets", ["category_id"])
    op.create_index(op.f("ix_money_budgets_ledger_id"), "money_budgets", ["ledger_id"])
    op.create_table(
        "money_settlements",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("ledger_id", sa.Uuid(), nullable=False),
        sa.Column("from_user", sa.Uuid(), nullable=True),
        sa.Column("to_user", sa.Uuid(), nullable=True),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("made_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("amount > 0", name="ck_money_settlements_amount"),
        sa.ForeignKeyConstraint(["from_user"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["ledger_id"], ["money_ledgers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["made_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["to_user"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_money_settlements_ledger_id"), "money_settlements", ["ledger_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_money_settlements_ledger_id"), table_name="money_settlements")
    op.drop_table("money_settlements")
    op.drop_index(op.f("ix_money_budgets_ledger_id"), table_name="money_budgets")
    op.drop_index(op.f("ix_money_budgets_category_id"), table_name="money_budgets")
    op.drop_table("money_budgets")
    op.drop_index(op.f("ix_money_shares_user_id"), table_name="money_shares")
    op.drop_table("money_shares")
    op.drop_index("ix_money_entries_ledger_day", table_name="money_entries")
    op.drop_index(op.f("ix_money_entries_category_id"), table_name="money_entries")
    op.drop_table("money_entries")
    op.drop_table("money_repeat_made")
    op.drop_index(op.f("ix_money_repeats_ledger_id"), table_name="money_repeats")
    op.drop_table("money_repeats")
    op.drop_index("ux_money_categories_title", table_name="money_categories")
    op.drop_index(op.f("ix_money_categories_ledger_id"), table_name="money_categories")
    op.drop_table("money_categories")
    op.drop_index(op.f("ix_money_ledgers_team_id"), table_name="money_ledgers")
    op.drop_table("money_ledgers")
