"""book templates: a book the team keeps to copy from

Revision ID: e4a9c1d07b25
Revises: d2c9f7a1e8b4
Create Date: 2026-12-31

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e4a9c1d07b25"
down_revision: str | Sequence[str] | None = "d2c9f7a1e8b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "books",
        sa.Column("is_template", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("books", "is_template")
