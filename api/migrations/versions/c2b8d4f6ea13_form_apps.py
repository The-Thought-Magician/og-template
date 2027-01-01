"""form apps: a form's design, and the counts, one-answer emails, pending answers and file uploads

Revision ID: c2b8d4f6ea13
Revises: b1a7c3e5d902
Create Date: 2026-12-31

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c2b8d4f6ea13"
down_revision: str | Sequence[str] | None = "b1a7c3e5d902"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "table_forms",
        sa.Column(
            "design",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.create_table(
        "form_counts",
        sa.Column("form_id", sa.Uuid(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("event", sa.String(), nullable=False),
        sa.Column("question", sa.String(), server_default="", nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["form_id"], ["table_forms.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("form_id", "day", "event", "question"),
    )
    op.create_table(
        "form_answer_emails",
        sa.Column("form_id", sa.Uuid(), nullable=False),
        sa.Column("address_hash", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["form_id"], ["table_forms.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("form_id", "address_hash"),
    )
    op.create_table(
        "form_pending",
        sa.Column("token_hash", sa.String(), nullable=False),
        sa.Column("form_id", sa.Uuid(), nullable=False),
        sa.Column("address_hash", sa.String(), nullable=False),
        sa.Column(
            "cells",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["form_id"], ["table_forms.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("token_hash"),
    )
    op.create_index("ix_form_pending_form_id", "form_pending", ["form_id"])
    op.create_table(
        "form_uploads",
        sa.Column("file_id", sa.Uuid(), nullable=False),
        sa.Column("form_id", sa.Uuid(), nullable=False),
        sa.Column("question", sa.String(), nullable=False),
        sa.Column("secret_hash", sa.String(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(["file_id"], ["files.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["form_id"], ["table_forms.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("file_id"),
    )
    op.create_index("ix_form_uploads_form_id", "form_uploads", ["form_id"])


def downgrade() -> None:
    op.drop_index("ix_form_uploads_form_id", table_name="form_uploads")
    op.drop_table("form_uploads")
    op.drop_index("ix_form_pending_form_id", table_name="form_pending")
    op.drop_table("form_pending")
    op.drop_table("form_answer_emails")
    op.drop_table("form_counts")
    op.drop_column("table_forms", "design")
