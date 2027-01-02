"""sql services: RDS and ElastiCache, Cloud SQL and Memorystore, Azure database and cache, Oracle
SQL

Revision ID: f2c8d41ba6e3
Revises: e1b7c30a95d2
Create Date: 2027-01-01

One migration for all the SQL services' tables. Each table is declared in app/cloud/sql/tables_*.py;
keep the two in step.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f2c8d41ba6e3"
down_revision: str | Sequence[str] | None = "e1b7c30a95d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EMPTY_JSON = sa.text("'{}'::jsonb")
NOW = sa.text("now()")


def big_id() -> sa.Column:
    return sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True)


def stamps() -> list[sa.Column]:
    """The created and updated times, as the models give them."""
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
    ]


def tags() -> sa.Column:
    return sa.Column("tags", postgresql.JSONB(), server_default=EMPTY_JSON, nullable=False)


def upgrade() -> None:
    # Amazon: RDS and ElastiCache.
    op.create_table(
        "cloud_sql_instances",
        big_id(),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("engine", sa.String(), nullable=False),
        sa.Column("engine_version", sa.String(), nullable=False),
        sa.Column("instance_class", sa.String(), nullable=False),
        sa.Column("storage_gb", sa.Integer(), nullable=True),
        sa.Column("master_user", sa.String(), nullable=True),
        sa.Column("db_name", sa.String(), nullable=True),
        sa.Column("secret", sa.String(), nullable=True),
        sa.Column("parameter_group", sa.String(), nullable=True),
        sa.Column("parameters", postgresql.JSONB(), server_default=EMPTY_JSON, nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("container_id", sa.String(), nullable=True),
        sa.Column("volume", sa.String(), nullable=True),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("pending_restore", sa.String(), nullable=True),
        tags(),
        *stamps(),
        sa.UniqueConstraint("kind", "name"),
    )
    op.create_table(
        "cloud_sql_snapshots",
        big_id(),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("engine", sa.String(), nullable=False),
        sa.Column("engine_version", sa.String(), nullable=False),
        sa.Column("instance_class", sa.String(), nullable=False),
        sa.Column("storage_gb", sa.Integer(), nullable=True),
        sa.Column("master_user", sa.String(), nullable=True),
        sa.Column("db_name", sa.String(), nullable=True),
        sa.Column("secret", sa.String(), nullable=True),
        sa.Column("data", sa.LargeBinary(), nullable=True),
        sa.Column("volume", sa.String(), nullable=True),
        sa.Column("file", sa.String(), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("status", sa.String(), server_default=sa.text("'available'"), nullable=False),
        tags(),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.UniqueConstraint("kind", "name"),
    )
    op.create_table(
        "cloud_sql_parameter_groups",
        big_id(),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("family", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=False),
        sa.Column("parameters", postgresql.JSONB(), server_default=EMPTY_JSON, nullable=False),
        tags(),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.UniqueConstraint("kind", "name"),
    )

    # Google: Cloud SQL and Memorystore. The instance id is a text key.
    op.create_table(
        "sql_instances",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("service", sa.String(), nullable=False),
        sa.Column("project", sa.String(), nullable=False),
        sa.Column("region", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("engine", sa.String(), nullable=False),
        sa.Column("version", sa.String(), nullable=False),
        sa.Column("phase", sa.String(), nullable=False),
        sa.Column("settings", postgresql.JSONB(), server_default=EMPTY_JSON, nullable=False),
        sa.Column("secret", sa.LargeBinary(), nullable=True),
        sa.Column("container_id", sa.String(), nullable=True),
        sa.Column("host_port", sa.Integer(), nullable=True, unique=True),
        sa.Column("pending", sa.String(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        *stamps(),
        sa.UniqueConstraint("service", "project", "region", "name"),
    )
    op.create_table(
        "sql_databases",
        big_id(),
        sa.Column(
            "instance_id",
            sa.String(),
            sa.ForeignKey("sql_instances.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("charset", sa.String(), server_default=sa.text("'UTF8'"), nullable=False),
        sa.Column(
            "collation", sa.String(), quote=True, server_default=sa.text("''"), nullable=False
        ),
        sa.UniqueConstraint("instance_id", "name"),
    )
    op.create_table(
        "sql_users",
        big_id(),
        sa.Column(
            "instance_id",
            sa.String(),
            sa.ForeignKey("sql_instances.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("name", sa.String(), nullable=False),
        sa.UniqueConstraint("instance_id", "name"),
    )
    op.create_table(
        "sql_backups",
        big_id(),
        sa.Column(
            "instance_id",
            sa.String(),
            sa.ForeignKey("sql_instances.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), server_default=sa.text("'ON_DEMAND'"), nullable=False),
        sa.Column("description", sa.String(), server_default=sa.text("''"), nullable=False),
        sa.Column("secret", sa.LargeBinary(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
    )
    op.create_table(
        "sql_operations",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("service", sa.String(), nullable=False),
        sa.Column("project", sa.String(), nullable=False),
        sa.Column("region", sa.String(), server_default=sa.text("''"), nullable=False),
        sa.Column("op_type", sa.String(), nullable=False),
        sa.Column("target", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
    )

    # Oracle: Autonomous Database and OCI Cache.
    op.create_table(
        "oracle_sql_instances",
        big_id(),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), server_default=sa.text("''"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("settings", postgresql.JSONB(), server_default=EMPTY_JSON, nullable=False),
        sa.Column("container", sa.String(), nullable=True),
        sa.Column("volume", sa.String(), nullable=True),
        sa.Column("host_port", sa.Integer(), nullable=True, unique=True),
        sa.Column("admin_sealed", sa.LargeBinary(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        *stamps(),
    )
    op.create_table(
        "oracle_sql_cache_users",
        big_id(),
        sa.Column("scope", sa.String(), server_default=sa.text("''"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("settings", postgresql.JSONB(), server_default=EMPTY_JSON, nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        *stamps(),
    )
    op.create_table(
        "oracle_sql_config_sets",
        big_id(),
        sa.Column("scope", sa.String(), server_default=sa.text("''"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("settings", postgresql.JSONB(), server_default=EMPTY_JSON, nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        *stamps(),
    )
    op.create_table(
        "oracle_sql_work_requests",
        big_id(),
        sa.Column("scope", sa.String(), server_default=sa.text("''"), nullable=False),
        sa.Column("operation", sa.String(), nullable=False),
        sa.Column("resource", sa.String(), nullable=False),
        sa.Column("status", sa.String(), server_default=sa.text("'SUCCEEDED'"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
    )
    op.create_table(
        "oracle_sql_backups",
        big_id(),
        sa.Column("scope", sa.String(), server_default=sa.text("''"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("database_id", sa.BigInteger(), nullable=False),
        sa.Column("db_name", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("retention_days", sa.Integer(), nullable=True),
        sa.Column("file", sa.String(), nullable=True),
        sa.Column("volume", sa.String(), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("time_started", sa.DateTime(timezone=True), nullable=True),
        sa.Column("time_ended", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        *stamps(),
    )

    # Azure: Database for PostgreSQL and Cache for Redis (and Managed Redis). Keys are UUIDs.
    op.create_table(
        "azure_sql_instances",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("subscription", sa.String(), nullable=False),
        sa.Column("resource_group", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False, unique=True),
        sa.Column("container_id", sa.String(), nullable=True),
        sa.Column("volume", sa.String(), nullable=False),
        sa.Column("memory_mb", sa.Integer(), nullable=False),
        sa.Column("properties", postgresql.JSONB(), server_default=EMPTY_JSON, nullable=False),
        sa.Column("secret", sa.LargeBinary(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.UniqueConstraint("kind", "subscription", "resource_group", "name"),
    )
    op.create_table(
        "azure_sql_databases",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "instance_id",
            sa.Uuid(),
            sa.ForeignKey("azure_sql_instances.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("properties", postgresql.JSONB(), server_default=EMPTY_JSON, nullable=False),
        sa.UniqueConstraint("instance_id", "name"),
    )
    op.create_table(
        "azure_sql_backups",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "instance_id",
            sa.Uuid(),
            sa.ForeignKey("azure_sql_instances.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("file", sa.String(), nullable=False),
        sa.Column("taken_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.UniqueConstraint("instance_id", "name"),
    )
    op.create_table(
        "azure_sql_parameters",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "instance_id",
            sa.Uuid(),
            sa.ForeignKey("azure_sql_instances.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("value", sa.String(), nullable=False),
        sa.UniqueConstraint("instance_id", "name"),
    )

    # The key's SQL name prefix (empty means every name, NULL means no SQL service).
    op.add_column("cloud_keys", sa.Column("sql_prefix", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("cloud_keys", "sql_prefix")
    for table in (
        "azure_sql_parameters",
        "azure_sql_backups",
        "azure_sql_databases",
        "azure_sql_instances",
        "oracle_sql_backups",
        "oracle_sql_work_requests",
        "oracle_sql_config_sets",
        "oracle_sql_cache_users",
        "oracle_sql_instances",
        "sql_operations",
        "sql_backups",
        "sql_users",
        "sql_databases",
        "sql_instances",
        "cloud_sql_parameter_groups",
        "cloud_sql_snapshots",
        "cloud_sql_instances",
    ):
        op.drop_table(table)
