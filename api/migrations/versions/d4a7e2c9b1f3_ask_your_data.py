"""teams keep whether the AI may read rows, and the questions asked of books

Revision ID: d4a7e2c9b1f3
Revises: b8d2f6a13c94
Create Date: 2026-12-31

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d4a7e2c9b1f3"
down_revision: str | Sequence[str] | None = "b8d2f6a13c94"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NOW = sa.text("now()")


def upgrade() -> None:
    op.add_column(
        "teams",
        sa.Column("ai_reads_rows", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.create_table(
        "book_asks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("book_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("question", sa.String(), nullable=False),
        sa.Column("sentence", sa.String(), nullable=False),
        sa.Column(
            "plan",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.ForeignKeyConstraint(["book_id"], ["books.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_book_asks_book_id"), "book_asks", ["book_id"])
    op.create_index(op.f("ix_book_asks_user_id"), "book_asks", ["user_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_book_asks_user_id"), table_name="book_asks")
    op.drop_index(op.f("ix_book_asks_book_id"), table_name="book_asks")
    op.drop_table("book_asks")
    op.drop_column("teams", "ai_reads_rows")
