"""tables: books, their tables, columns, rows, links and files in cells

Revision ID: 7ac117ed4025
Revises: 9d2e6b4a1c07
Create Date: 2026-12-31

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "7ac117ed4025"
down_revision: str | Sequence[str] | None = "9d2e6b4a1c07"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("books", "book_tables", "table_columns", "table_rows", "row_links", "row_files")


def key() -> sa.Column[sa.Uuid[object]]:
    return sa.Column("id", sa.Uuid(), primary_key=True)


def owned_by(name: str, table: str, *, primary_key: bool = False) -> sa.Column[sa.Uuid[object]]:
    """A column whose row goes when the row it names goes."""
    return sa.Column(
        name,
        sa.Uuid(),
        sa.ForeignKey(f"{table}.id", ondelete="CASCADE"),
        primary_key=primary_key,
        nullable=False,
    )


def made(name: str = "created_at") -> sa.Column[sa.DateTime]:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def jsonb(name: str) -> sa.Column[dict[str, object]]:
    return sa.Column(
        name,
        postgresql.JSONB(),
        server_default=sa.text("'{}'::jsonb"),
        nullable=False,
    )


def index(table: str, *columns: str) -> None:
    op.create_index(f"ix_{table}_{'_'.join(columns)}", table, list(columns))


def upgrade() -> None:
    op.create_table(
        "books",
        key(),
        owned_by("team_id", "teams"),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("colour", sa.String(), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True)),
        made(),
    )
    index("books", "team_id")
    op.create_table(
        "book_tables",
        key(),
        owned_by("book_id", "books"),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
    )
    index("book_tables", "book_id")
    op.create_table(
        "table_columns",
        key(),
        owned_by("table_id", "book_tables"),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        jsonb("options"),
        sa.Column("position", sa.Integer(), nullable=False),
    )
    index("table_columns", "table_id")
    op.create_index(
        "ux_table_columns_title",
        "table_columns",
        ["table_id", sa.text("lower(title)")],
        unique=True,
    )
    op.create_table(
        "table_rows",
        key(),
        owned_by("table_id", "book_tables"),
        jsonb("cells"),
        sa.Column("position", sa.Integer(), nullable=False),
        made(),
        made("updated_at"),
        sa.Column(
            "created_by",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
        ),
    )
    index("table_rows", "table_id")
    index("table_rows", "created_by")
    op.create_table(
        "row_links",
        owned_by("column_id", "table_columns", primary_key=True),
        owned_by("row_id", "table_rows", primary_key=True),
        owned_by("target_id", "table_rows", primary_key=True),
        sa.Column("position", sa.Integer(), nullable=False),
    )
    # Found by the row a delete removes, and by the row it points at, so both need an index.
    index("row_links", "row_id")
    op.create_index("ix_row_links_target", "row_links", ["target_id", "column_id"])
    op.create_table(
        "row_files",
        owned_by("column_id", "table_columns", primary_key=True),
        owned_by("row_id", "table_rows", primary_key=True),
        sa.Column(
            "file_id",
            sa.Uuid(),
            sa.ForeignKey("files.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
    )
    index("row_files", "row_id")
    index("row_files", "file_id")


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_table(table)
