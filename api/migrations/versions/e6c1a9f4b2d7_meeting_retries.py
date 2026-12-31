"""meeting parts and notes keep when their state changed, and the unique keys have names

Revision ID: e6c1a9f4b2d7
Revises: a7d3f0e95c12
Create Date: 2026-12-31

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e6c1a9f4b2d7"
down_revision: str | Sequence[str] | None = "a7d3f0e95c12"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "meetings",
        sa.Column(
            "notes_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.add_column(
        "meeting_parts",
        sa.Column(
            "state_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )
    op.drop_constraint("meeting_parts_key_key", "meeting_parts", type_="unique")
    op.create_unique_constraint("uq_meeting_parts_key", "meeting_parts", ["key"])
    op.drop_constraint("meeting_parts_meeting_id_number_key", "meeting_parts", type_="unique")
    op.create_unique_constraint(
        "uq_meeting_parts_number", "meeting_parts", ["meeting_id", "number"]
    )


def downgrade() -> None:
    op.drop_constraint("uq_meeting_parts_number", "meeting_parts", type_="unique")
    op.create_unique_constraint(
        "meeting_parts_meeting_id_number_key", "meeting_parts", ["meeting_id", "number"]
    )
    op.drop_constraint("uq_meeting_parts_key", "meeting_parts", type_="unique")
    op.create_unique_constraint("meeting_parts_key_key", "meeting_parts", ["key"])
    op.drop_column("meeting_parts", "state_at")
    op.drop_column("meetings", "notes_at")
