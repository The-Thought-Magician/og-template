"""public links of table views

Revision ID: b8d4f0e23a17
Revises: c5e8a2d1f409
Create Date: 2026-12-31

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b8d4f0e23a17"
down_revision: str | Sequence[str] | None = "c5e8a2d1f409"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "view_links",
        sa.Column(
            "view_id",
            sa.Uuid(),
            sa.ForeignKey("table_views.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("token_hash", sa.String(), nullable=False, unique=True),
        sa.Column("columns", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_table("view_links")
