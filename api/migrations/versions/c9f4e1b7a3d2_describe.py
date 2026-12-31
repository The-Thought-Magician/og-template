"""describe: sample rows, and the AI changes to a book kept for undo

Revision ID: c9f4e1b7a3d2
Revises: b3e8d5a0c716
Create Date: 2026-12-31

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c9f4e1b7a3d2"
down_revision: str | Sequence[str] | None = "b3e8d5a0c716"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "table_rows",
        sa.Column("sample", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.create_table(
        "book_actions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("book_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("what", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column(
            "made",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "plan",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["book_id"], ["books.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_book_actions_book_id"), "book_actions", ["book_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_book_actions_book_id"), table_name="book_actions")
    op.drop_table("book_actions")
    op.drop_column("table_rows", "sample")
