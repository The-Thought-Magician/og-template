"""board extras: templates, share links, comment writers, card links and rules

Revision ID: 9d2e6b4a1c07
Revises: f3b1a8c40d27
Create Date: 2026-12-26

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9d2e6b4a1c07"
down_revision: str | Sequence[str] | None = "f3b1a8c40d27"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "boards",
        sa.Column("is_template", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column("boards", sa.Column("share_hash", sa.String(), nullable=True))
    op.create_unique_constraint("boards_share_hash_key", "boards", ["share_hash"])
    op.add_column("card_comments", sa.Column("writer", sa.String(), nullable=True))
    op.create_table(
        "card_links",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("card_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("url", sa.String(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["card_id"], ["cards.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_card_links_card_id", "card_links", ["card_id"])
    op.create_table(
        "board_rules",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("board_id", sa.Uuid(), nullable=False),
        sa.Column("trigger", sa.String(), nullable=False),
        sa.Column("list_id", sa.Uuid(), nullable=True),
        sa.Column("label_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("to_list_id", sa.Uuid(), nullable=True),
        sa.Column("with_label_id", sa.Uuid(), nullable=True),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("days", sa.Integer(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["board_id"], ["boards.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["list_id"], ["board_lists.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["label_id"], ["board_labels.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["to_list_id"], ["board_lists.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["with_label_id"], ["board_labels.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_board_rules_board_id", "board_rules", ["board_id"])
    op.create_index("ix_board_rules_user_id", "board_rules", ["user_id"])


def downgrade() -> None:
    op.drop_table("board_rules")
    op.drop_table("card_links")
    op.drop_column("card_comments", "writer")
    op.drop_constraint("boards_share_hash_key", "boards", type_="unique")
    op.drop_column("boards", "share_hash")
    op.drop_column("boards", "is_template")
