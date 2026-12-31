"""automations keep when they were last turned on, so a timed trigger waits for its next time

Revision ID: a3e9d2b7c4f1
Revises: f1a6c3d8b5e9
Create Date: 2026-12-31

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a3e9d2b7c4f1"
down_revision: str | Sequence[str] | None = "f1a6c3d8b5e9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "automations",
        sa.Column("turned_on_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("automations", "turned_on_at")
