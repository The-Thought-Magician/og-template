"""the secrets of the four clouds, and the keys that reach them

Revision ID: c4a1f0d83e27
Revises: b7d2e94c1a60
Create Date: 2027-01-01

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c4a1f0d83e27"
down_revision: str | Sequence[str] | None = "b7d2e94c1a60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Old keys are Amazon keys with no secret prefix, so they can use no secrets.
    op.add_column(
        "cloud_keys",
        sa.Column("cloud", sa.String(), server_default=sa.text("'amazon'"), nullable=False),
    )
    op.add_column("cloud_keys", sa.Column("secret_prefix", sa.String(), nullable=True))
    op.add_column("cloud_keys", sa.Column("public_key", sa.String(), nullable=True))
    op.add_column(
        "cloud_keys",
        sa.Column(
            "settings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.alter_column("cloud_keys", "secret", existing_type=sa.LargeBinary(), nullable=True)
    op.create_table(
        "cloud_secrets",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("cloud", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), server_default=sa.text("''"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column(
            "settings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("purge_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("cloud", "scope", "name"),
    )
    op.create_table(
        "cloud_secret_versions",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("secret_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("value", sa.LargeBinary(), nullable=True),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column(
            "labels",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "settings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["secret_id"], ["cloud_secrets.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("secret_id", "name"),
    )
    op.create_index(
        op.f("ix_cloud_secret_versions_secret_id"),
        "cloud_secret_versions",
        ["secret_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_cloud_secret_versions_secret_id"), table_name="cloud_secret_versions")
    op.drop_table("cloud_secret_versions")
    op.drop_table("cloud_secrets")
    op.execute("DELETE FROM cloud_keys WHERE secret IS NULL")
    op.alter_column("cloud_keys", "secret", existing_type=sa.LargeBinary(), nullable=False)
    op.drop_column("cloud_keys", "settings")
    op.drop_column("cloud_keys", "public_key")
    op.drop_column("cloud_keys", "secret_prefix")
    op.drop_column("cloud_keys", "cloud")
