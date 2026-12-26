"""boards: lists, cards, labels, people, checklists, comments, files and activity

Revision ID: f3b1a8c40d27
Revises: c7e2a94f1b36
Create Date: 2026-12-26

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f3b1a8c40d27"
down_revision: str | Sequence[str] | None = "c7e2a94f1b36"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = (
    "boards",
    "board_lists",
    "cards",
    "board_labels",
    "card_labels",
    "card_people",
    "checklists",
    "checklist_items",
    "card_comments",
    "card_files",
    "board_activity",
)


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


def person(name: str) -> sa.Column[sa.Uuid[object]]:
    """An account that may be deleted while the row stays."""
    return sa.Column(name, sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"))


def text(name: str) -> sa.Column[str]:
    return sa.Column(name, sa.String(), nullable=False)


def position() -> sa.Column[int]:
    return sa.Column("position", sa.Integer(), nullable=False)


def time(name: str) -> sa.Column[sa.DateTime]:
    return sa.Column(name, sa.DateTime(timezone=True))


def made(name: str = "created_at") -> sa.Column[sa.DateTime]:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def flag(name: str) -> sa.Column[bool]:
    return sa.Column(name, sa.Boolean(), server_default=sa.false(), nullable=False)


def index(table: str, *columns: str) -> None:
    op.create_index(f"ix_{table}_{'_'.join(columns)}", table, list(columns))


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm SCHEMA public")
    op.create_table(
        "boards",
        key(),
        owned_by("team_id", "teams"),
        text("title"),
        text("colour"),
        time("archived_at"),
        made(),
    )
    index("boards", "team_id")
    op.create_table(
        "board_lists",
        key(),
        owned_by("board_id", "boards"),
        text("title"),
        position(),
        time("archived_at"),
    )
    index("board_lists", "board_id")
    op.create_table(
        "cards",
        key(),
        owned_by("board_id", "boards"),
        owned_by("list_id", "board_lists"),
        text("title"),
        sa.Column("description", sa.String(), server_default="", nullable=False),
        time("due_at"),
        flag("due_done"),
        position(),
        time("archived_at"),
        made(),
        made("updated_at"),
    )
    index("cards", "board_id")
    index("cards", "list_id")
    for column in ("title", "description"):
        op.create_index(
            f"ix_cards_{column}_trgm",
            "cards",
            [column],
            postgresql_using="gin",
            postgresql_ops={column: "public.gin_trgm_ops"},
        )
    op.create_table(
        "board_labels",
        key(),
        owned_by("board_id", "boards"),
        text("name"),
        text("colour"),
        made(),
    )
    index("board_labels", "board_id")
    op.create_table(
        "card_labels",
        owned_by("card_id", "cards", primary_key=True),
        owned_by("label_id", "board_labels", primary_key=True),
    )
    index("card_labels", "label_id")
    op.create_table(
        "card_people",
        owned_by("card_id", "cards", primary_key=True),
        owned_by("user_id", "users", primary_key=True),
    )
    index("card_people", "user_id")
    op.create_table("checklists", key(), owned_by("card_id", "cards"), text("title"), position())
    index("checklists", "card_id")
    op.create_table(
        "checklist_items",
        key(),
        owned_by("checklist_id", "checklists"),
        text("text"),
        flag("done"),
        position(),
    )
    index("checklist_items", "checklist_id")
    op.create_table(
        "card_comments",
        key(),
        owned_by("card_id", "cards"),
        person("user_id"),
        text("text"),
        made(),
    )
    index("card_comments", "card_id")
    index("card_comments", "user_id")
    op.create_table(
        "card_files",
        owned_by("card_id", "cards", primary_key=True),
        owned_by("file_id", "files", primary_key=True),
        made(),
    )
    index("card_files", "file_id")
    op.create_table(
        "board_activity",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), primary_key=True),
        owned_by("board_id", "boards"),
        owned_by("card_id", "cards"),
        person("user_id"),
        text("kind"),
        person("person_id"),
        sa.Column("name", sa.String()),
        made(),
    )
    index("board_activity", "board_id", "id")
    index("board_activity", "card_id")
    index("board_activity", "user_id")
    index("board_activity", "person_id")


def downgrade() -> None:
    # pg_trgm stays: something else in the database may use it by now.
    for table in reversed(TABLES):
        op.drop_table(table)
