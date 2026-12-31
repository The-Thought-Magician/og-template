"""runs keep how many of their steps are done, so a run that is tried again does no step twice

Revision ID: f1a6c3d8b5e9
Revises: d4a7e2c9b1f3
Create Date: 2026-12-31

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f1a6c3d8b5e9"
down_revision: str | Sequence[str] | None = "d4a7e2c9b1f3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "automation_runs",
        sa.Column("steps_done", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("automation_runs", "steps_done")
