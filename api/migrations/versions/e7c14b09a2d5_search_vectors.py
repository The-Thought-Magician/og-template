"""search vectors

Revision ID: e7c14b09a2d5
Revises: ab3699f4ae64
Create Date: 2026-12-26 13:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "e7c14b09a2d5"
down_revision: str | Sequence[str] | None = "ab3699f4ae64"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "search_vectors",
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("vector", postgresql.ARRAY(sa.Double()), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("owner_id", "id"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("search_vectors")
