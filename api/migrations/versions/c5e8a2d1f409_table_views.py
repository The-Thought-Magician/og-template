"""table views, row history and row comments

Revision ID: c5e8a2d1f409
Revises: 7ac117ed4025
Create Date: 2026-12-31

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c5e8a2d1f409"
down_revision: str | Sequence[str] | None = "7ac117ed4025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "table_views",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "table_id",
            sa.Uuid(),
            sa.ForeignKey("book_tables.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column(
            "options",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
    )
    # Every table there is gets its grid view, so every table has at least one.
    op.execute(
        "INSERT INTO table_views (id, table_id, title, kind, options, position) "
        "SELECT gen_random_uuid(), id, 'Grid', 'grid', '{}'::jsonb, 1 FROM book_tables"
    )
    op.create_table(
        "row_changes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "row_id",
            sa.Uuid(),
            sa.ForeignKey("table_rows.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column(
            "cells",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index("ix_row_changes_row_id", "row_changes", ["row_id", "created_at"])
    op.create_table(
        "row_comments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "row_id",
            sa.Uuid(),
            sa.ForeignKey("table_rows.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
        sa.Column("text", sa.String(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_table("row_comments")
    op.drop_table("row_changes")
    op.drop_table("table_views")
