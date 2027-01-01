"""CRMs: books with People, Companies and Deals, their roles, chances and stale days

Revision ID: d3c9e5a7fb24
Revises: a3e9d2b7c4f1
Create Date: 2027-01-01

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d3c9e5a7fb24"
down_revision: str | Sequence[str] | None = "a3e9d2b7c4f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "crm_books",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("book_id", sa.UUID(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column(
            "roles",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "chances",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("stale_days", sa.Integer(), server_default=sa.text("14"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["book_id"], ["books.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("book_id"),
    )

    op.create_table(
        "crm_entries",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("crm_id", sa.UUID(), nullable=False),
        sa.Column("row_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("text", sa.String(), nullable=False),
        sa.Column("days", sa.Integer(), nullable=True),
        sa.Column("meeting_id", sa.UUID(), nullable=True),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column(
            "at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(["crm_id"], ["crm_books.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["row_id"], ["table_rows.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["meeting_id"], ["meetings.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_crm_entries_crm_id"), "crm_entries", ["crm_id"])
    op.create_index(op.f("ix_crm_entries_row_id"), "crm_entries", ["row_id"])
    op.create_index(op.f("ix_crm_entries_meeting_id"), "crm_entries", ["meeting_id"])
    op.create_index(op.f("ix_crm_entries_user_id"), "crm_entries", ["user_id"])

    op.create_table(
        "crm_tasks",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("crm_id", sa.UUID(), nullable=False),
        sa.Column("text", sa.String(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("done", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("row_id", sa.UUID(), nullable=True),
        sa.Column("person_id", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["crm_id"], ["crm_books.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["row_id"], ["table_rows.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["person_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_crm_tasks_crm_id"), "crm_tasks", ["crm_id"])
    op.create_index(op.f("ix_crm_tasks_day"), "crm_tasks", ["day"])
    op.create_index(op.f("ix_crm_tasks_row_id"), "crm_tasks", ["row_id"])
    op.create_index(op.f("ix_crm_tasks_person_id"), "crm_tasks", ["person_id"])


def downgrade() -> None:
    op.drop_table("crm_tasks")
    op.drop_table("crm_entries")
    op.drop_table("crm_books")
