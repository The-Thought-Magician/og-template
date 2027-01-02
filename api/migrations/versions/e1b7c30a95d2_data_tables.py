"""data services: DynamoDB, Table Storage, Cosmos DB, Firestore, Bigtable and Oracle NoSQL tables

Revision ID: e1b7c30a95d2
Revises: d93a5e7c1b48
Create Date: 2027-01-01

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "e1b7c30a95d2"
down_revision: str | Sequence[str] | None = "d93a5e7c1b48"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NOW = sa.text("now()")
EMPTY_OBJECT = sa.text("'{}'::jsonb")
EMPTY_LIST = sa.text("'[]'::jsonb")
FALSE = sa.text("false")


def _id() -> sa.Column:
    return sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True)


def _stamp(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=NOW, nullable=False)


def _fk(column: str, target: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint([column], [target], ondelete="CASCADE")


def _dynamo_tables() -> None:
    op.create_table(
        "dynamo_tables",
        _id(),
        sa.Column("name", sa.Text(), nullable=False, unique=True),
        sa.Column("table_id", sa.String(36), nullable=False),
        sa.Column("status", sa.String(32), server_default="ACTIVE", nullable=False),
        sa.Column("key_schema", JSONB, server_default=EMPTY_LIST, nullable=False),
        sa.Column("attribute_definitions", JSONB, server_default=EMPTY_LIST, nullable=False),
        sa.Column("billing_mode", sa.String(32), server_default="PROVISIONED", nullable=False),
        sa.Column("provisioned", JSONB, server_default=EMPTY_OBJECT, nullable=False),
        sa.Column("on_demand", JSONB, nullable=True),
        sa.Column("warm", JSONB, nullable=True),
        sa.Column("table_class", sa.String(32), server_default="STANDARD", nullable=False),
        sa.Column("sse", JSONB, nullable=True),
        sa.Column("deletion_protection", sa.Boolean(), server_default=FALSE, nullable=False),
        sa.Column("stream_enabled", sa.Boolean(), server_default=FALSE, nullable=False),
        sa.Column("stream_view", sa.String(32), nullable=True),
        sa.Column("stream_label", sa.String(40), nullable=True),
        sa.Column("ttl_attribute", sa.Text(), nullable=True),
        sa.Column("ttl_enabled", sa.Boolean(), server_default=FALSE, nullable=False),
        sa.Column("pitr_enabled", sa.Boolean(), server_default=FALSE, nullable=False),
        sa.Column("pitr_days", sa.Integer(), server_default="35", nullable=False),
        sa.Column("pitr_started", sa.DateTime(timezone=True), nullable=True),
        sa.Column("tags", JSONB, server_default=EMPTY_OBJECT, nullable=False),
        sa.Column("policy", sa.Text(), nullable=True),
        sa.Column("policy_revision", sa.String(64), nullable=True),
        _stamp("created_at"),
        _stamp("updated_at"),
    )


def _dynamo_indexes() -> None:
    op.create_table(
        "dynamo_indexes",
        _id(),
        sa.Column("table_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(3), nullable=False),
        sa.Column("key_schema", JSONB, server_default=EMPTY_LIST, nullable=False),
        sa.Column("projection", JSONB, server_default=EMPTY_OBJECT, nullable=False),
        sa.Column("provisioned", JSONB, nullable=True),
        sa.Column("status", sa.String(32), server_default="ACTIVE", nullable=False),
        _fk("table_id", "dynamo_tables.id"),
        sa.UniqueConstraint("table_id", "name"),
    )
    op.create_index("ix_dynamo_indexes_table_id", "dynamo_indexes", ["table_id"])


def _dynamo_items() -> None:
    op.create_table(
        "dynamo_items",
        _id(),
        sa.Column("table_id", sa.BigInteger(), nullable=False),
        sa.Column("hk", sa.Text(), nullable=False),
        sa.Column("rk_key", sa.Text(), server_default="", nullable=False),
        sa.Column("rk_s", sa.Text(collation="C"), nullable=True),
        sa.Column("rk_n", sa.Numeric(), nullable=True),
        sa.Column("rk_b", sa.LargeBinary(), nullable=True),
        sa.Column("attrs", JSONB, nullable=False),
        sa.Column("size", sa.Integer(), server_default="0", nullable=False),
        _fk("table_id", "dynamo_tables.id"),
        sa.UniqueConstraint("table_id", "hk", "rk_key"),
    )
    op.create_index("dynamo_items_sort_s", "dynamo_items", ["table_id", "hk", "rk_s"])
    op.create_index("dynamo_items_sort_n", "dynamo_items", ["table_id", "hk", "rk_n"])
    op.create_index("dynamo_items_sort_b", "dynamo_items", ["table_id", "hk", "rk_b"])


def _dynamo_index_items() -> None:
    op.create_table(
        "dynamo_index_items",
        _id(),
        sa.Column("index_id", sa.BigInteger(), nullable=False),
        sa.Column("table_id", sa.BigInteger(), nullable=False),
        sa.Column("base_id", sa.BigInteger(), nullable=False),
        sa.Column("hk", sa.Text(), nullable=False),
        sa.Column("base_hk", sa.Text(), nullable=False),
        sa.Column("base_rk_key", sa.Text(), server_default="", nullable=False),
        sa.Column("rk_s", sa.Text(collation="C"), nullable=True),
        sa.Column("rk_n", sa.Numeric(), nullable=True),
        sa.Column("rk_b", sa.LargeBinary(), nullable=True),
        sa.Column("projected", JSONB, server_default=EMPTY_OBJECT, nullable=False),
        sa.ForeignKeyConstraint(["index_id"], ["dynamo_indexes.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["table_id"], ["dynamo_tables.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["base_id"], ["dynamo_items.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("index_id", "base_id"),
    )
    op.create_index(
        "dynamo_index_items_key",
        "dynamo_index_items",
        ["index_id", "hk", "rk_s", "base_hk", "base_rk_key"],
    )
    op.create_index("ix_dynamo_index_items_base_id", "dynamo_index_items", ["base_id"])


def _dynamo_changes_and_streams() -> None:
    op.create_table(
        "dynamo_item_changes",
        _id(),
        sa.Column("table_id", sa.BigInteger(), nullable=False),
        sa.Column("hk", sa.Text(), nullable=False),
        sa.Column("rk_key", sa.Text(), server_default="", nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("before", JSONB, nullable=True),
        _fk("table_id", "dynamo_tables.id"),
    )
    op.create_index("dynamo_item_changes_time", "dynamo_item_changes", ["table_id", "changed_at"])
    op.create_table(
        "dynamo_streams",
        _id(),
        sa.Column("table_id", sa.BigInteger(), nullable=False),
        sa.Column("label", sa.String(40), nullable=False, unique=True),
        sa.Column("view_type", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), server_default="ENABLED", nullable=False),
        _stamp("created_at"),
        _fk("table_id", "dynamo_tables.id"),
    )
    op.create_index("ix_dynamo_streams_table_id", "dynamo_streams", ["table_id"])
    op.create_table(
        "dynamo_stream_records",
        _id(),
        sa.Column("stream_id", sa.BigInteger(), nullable=False),
        sa.Column("event", sa.String(8), nullable=False),
        sa.Column("keys", JSONB, nullable=False),
        sa.Column("old_image", JSONB, nullable=True),
        sa.Column("new_image", JSONB, nullable=True),
        _stamp("created_at"),
        sa.Column("size", sa.Integer(), server_default="0", nullable=False),
        sa.Column("service", sa.Boolean(), server_default=FALSE, nullable=False),
        _fk("stream_id", "dynamo_streams.id"),
    )
    op.create_index(
        "dynamo_stream_records_time", "dynamo_stream_records", ["stream_id", "created_at"]
    )


def _dynamo_tokens_and_backups() -> None:
    op.create_table(
        "dynamo_tokens",
        sa.Column("token", sa.String(64), primary_key=True),
        sa.Column("cloud_key", sa.String(128), nullable=False),
        sa.Column("payload", sa.String(64), nullable=False),
        sa.Column("response", JSONB, nullable=True),
        _stamp("created_at"),
    )
    op.create_table(
        "dynamo_backups",
        _id(),
        sa.Column("arn", sa.Text(), nullable=False, unique=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("table_name", sa.Text(), nullable=False),
        sa.Column("source_table_id", sa.String(36), nullable=False),
        sa.Column("definition", JSONB, nullable=False),
        sa.Column("item_count", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("status", sa.String(16), server_default="AVAILABLE", nullable=False),
        _stamp("created_at"),
    )
    op.create_index("ix_dynamo_backups_table_name", "dynamo_backups", ["table_name"])
    op.create_table(
        "dynamo_backup_items",
        _id(),
        sa.Column("backup_id", sa.BigInteger(), nullable=False),
        sa.Column("hk", sa.Text(), nullable=False),
        sa.Column("rk_key", sa.Text(), server_default="", nullable=False),
        sa.Column("attrs", JSONB, nullable=False),
        sa.ForeignKeyConstraint(["backup_id"], ["dynamo_backups.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("backup_id", "hk", "rk_key"),
    )
    op.create_index("ix_dynamo_backup_items_backup_id", "dynamo_backup_items", ["backup_id"])


def _azure_tables() -> None:
    op.create_table(
        "azure_tables",
        sa.Column("account", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), primary_key=True),
        sa.Column("acl", JSONB, server_default=EMPTY_LIST, nullable=False),
        _stamp("created_at"),
    )
    op.create_table(
        "azure_entities",
        sa.Column("account", sa.String(), primary_key=True),
        sa.Column("table_name", sa.String(), primary_key=True),
        sa.Column("partition_key", sa.String(collation="C"), primary_key=True),
        sa.Column("row_key", sa.String(collation="C"), primary_key=True),
        sa.Column("stamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("props", JSONB, nullable=False),
    )
    op.create_index("azure_entities_table", "azure_entities", ["account", "table_name"])


def _azure_cosmos() -> None:
    op.create_table(
        "azure_cosmos_databases",
        sa.Column("account", sa.String(), primary_key=True),
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("rid", sa.String(), nullable=False),
        _stamp("created_at"),
    )
    op.create_table(
        "azure_cosmos_containers",
        sa.Column("account", sa.String(), primary_key=True),
        sa.Column("database", sa.String(), primary_key=True),
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("rid", sa.String(), nullable=False),
        sa.Column("paths", JSONB, nullable=False),
        sa.Column("indexing", JSONB, server_default=EMPTY_OBJECT, nullable=False),
        sa.Column("default_ttl", sa.Integer(), nullable=True),
        sa.Column("offer", sa.Integer(), server_default="400", nullable=False),
        sa.Column("offer_rid", sa.String(), nullable=False),
        sa.Column("lsn", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("unique_keys", JSONB, server_default=EMPTY_LIST, nullable=False),
        _stamp("created_at"),
    )
    op.create_table(
        "azure_cosmos_unique_keys",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("account", sa.String(), nullable=False),
        sa.Column("database", sa.String(), nullable=False),
        sa.Column("container", sa.String(), nullable=False),
        sa.Column("constraint_no", sa.Integer(), nullable=False),
        sa.Column("pk_hash", sa.String(64), nullable=False),
        sa.Column("value_hash", sa.String(64), nullable=False),
        sa.Column("pk", sa.String(), nullable=False),
        sa.Column("item_id", sa.String(), nullable=False),
    )
    op.create_index(
        "azure_cosmos_unique_value",
        "azure_cosmos_unique_keys",
        ["account", "database", "container", "constraint_no", "pk_hash", "value_hash"],
        unique=True,
    )
    op.create_table(
        "azure_cosmos_items",
        sa.Column("account", sa.String(), primary_key=True),
        sa.Column("database", sa.String(), primary_key=True),
        sa.Column("container", sa.String(), primary_key=True),
        sa.Column("pk", sa.String(), primary_key=True),
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("doc", JSONB, nullable=False),
        sa.Column("lsn", sa.BigInteger(), nullable=False),
    )
    op.create_index(
        "azure_cosmos_items_feed", "azure_cosmos_items", ["account", "database", "container", "lsn"]
    )
    op.create_table(
        "azure_cosmos_users",
        sa.Column("account", sa.String(), primary_key=True),
        sa.Column("database", sa.String(), primary_key=True),
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("rid", sa.String(), nullable=False),
    )
    op.create_table(
        "azure_cosmos_permissions",
        sa.Column("account", sa.String(), primary_key=True),
        sa.Column("database", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), primary_key=True),
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("rid", sa.String(), nullable=False),
        sa.Column("mode", sa.String(), nullable=False),
        sa.Column("resource", sa.String(), nullable=False),
    )


def _firestore() -> None:
    op.create_table(
        "firestore_documents",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("database", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("collection", sa.Text(), nullable=False),
        sa.Column("collection_id", sa.Text(), nullable=False),
        sa.Column("fields", JSONB, nullable=False),
        sa.Column("create_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("update_time", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("database", "name", name="uq_firestore_documents_name"),
    )
    op.create_index(
        "ix_firestore_documents_collection",
        "firestore_documents",
        ["database", "collection", "name"],
    )
    op.create_index(
        "ix_firestore_documents_group", "firestore_documents", ["database", "collection_id", "name"]
    )
    op.create_table(
        "firestore_transactions",
        sa.Column("id", sa.LargeBinary(), primary_key=True),
        sa.Column("database", sa.Text(), nullable=False),
        sa.Column("read_only", sa.Boolean(), nullable=False),
        sa.Column("started", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "firestore_transaction_reads",
        sa.Column("transaction_id", sa.LargeBinary(), primary_key=True),
        sa.Column("name", sa.Text(), primary_key=True),
        sa.Column("update_time", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["transaction_id"], ["firestore_transactions.id"], ondelete="CASCADE"
        ),
    )


def _bigtable_admin() -> None:
    op.create_table(
        "bigtable_instances",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("project", sa.Text(), nullable=False),
        sa.Column("instance_id", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("type_", sa.Text(), nullable=False),
        sa.Column("edition", sa.Text(), nullable=False),
        sa.Column("labels", JSONB, nullable=False),
        sa.Column("tags", JSONB, nullable=False),
        sa.Column("create_time", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("project", "instance_id", name="uq_bigtable_instances"),
    )
    op.create_table(
        "bigtable_clusters",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("instance_id", sa.BigInteger(), nullable=False),
        sa.Column("cluster_id", sa.Text(), nullable=False),
        sa.Column("location", sa.Text(), nullable=False),
        sa.Column("serve_nodes", sa.Integer(), nullable=False),
        sa.Column("node_scaling_factor", sa.Text(), nullable=False),
        sa.Column("default_storage_type", sa.Text(), nullable=False),
        sa.Column("encryption", JSONB, nullable=True),
        sa.ForeignKeyConstraint(["instance_id"], ["bigtable_instances.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("instance_id", "cluster_id", name="uq_bigtable_clusters"),
    )
    op.create_table(
        "bigtable_app_profiles",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("instance_id", sa.BigInteger(), nullable=False),
        sa.Column("profile_id", sa.Text(), nullable=False),
        sa.Column("etag", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("settings", JSONB, nullable=False),
        sa.ForeignKeyConstraint(["instance_id"], ["bigtable_instances.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("instance_id", "profile_id", name="uq_bigtable_profiles"),
    )
    op.create_table(
        "bigtable_tables",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("instance_id", sa.BigInteger(), nullable=False),
        sa.Column("table_id", sa.Text(), nullable=False),
        sa.Column("granularity", sa.Text(), nullable=False),
        sa.Column("column_families", JSONB, nullable=False),
        sa.Column("deletion_protection", sa.Boolean(), nullable=False),
        sa.Column("create_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("change_stream_retention", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(["instance_id"], ["bigtable_instances.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("instance_id", "table_id", name="uq_bigtable_tables"),
    )
    op.create_table(
        "bigtable_cells",
        sa.Column("table_id", sa.BigInteger(), primary_key=True),
        sa.Column("row_key", sa.LargeBinary(), primary_key=True),
        sa.Column("family", sa.Text(), primary_key=True),
        sa.Column("qualifier", sa.LargeBinary(), primary_key=True),
        sa.Column("ts", sa.BigInteger(), primary_key=True),
        sa.Column("value", sa.LargeBinary(), nullable=False),
        sa.Column("labels", JSONB, nullable=False),
        sa.ForeignKeyConstraint(["table_id"], ["bigtable_tables.id"], ondelete="CASCADE"),
    )
    op.create_table(
        "bigtable_change_log",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("table_id", sa.BigInteger(), nullable=False),
        sa.Column("commit_ts", sa.BigInteger(), nullable=False),
        sa.Column("row_key", sa.LargeBinary(), nullable=False),
        sa.Column("mutations", JSONB, nullable=False),
        sa.ForeignKeyConstraint(["table_id"], ["bigtable_tables.id"], ondelete="CASCADE"),
    )
    op.create_index("ix_bigtable_change_log_table", "bigtable_change_log", ["table_id", "id"])


def _firestore_admin() -> None:
    op.create_table(
        "firestore_databases",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("project", sa.Text(), nullable=False),
        sa.Column("database_id", sa.Text(), nullable=False),
        sa.Column("body", JSONB, nullable=False),
        sa.Column("etag", sa.Text(), nullable=False),
        sa.Column("create_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("update_time", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("project", "database_id", name="uq_firestore_databases"),
    )
    op.create_table(
        "firestore_indexes",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("database", sa.Text(), nullable=False),
        sa.Column("collection_group", sa.Text(), nullable=False),
        sa.Column("index_id", sa.Text(), nullable=False),
        sa.Column("shape", sa.Text(), nullable=False),
        sa.Column("body", JSONB, nullable=False),
        sa.Column("create_time", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "database", "collection_group", "index_id", name="uq_firestore_indexes"
        ),
    )
    op.create_index(
        "ix_firestore_indexes_shape", "firestore_indexes", ["database", "collection_group", "shape"]
    )
    op.create_table(
        "firestore_field_configs",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("database", sa.Text(), nullable=False),
        sa.Column("collection_group", sa.Text(), nullable=False),
        sa.Column("field_path", sa.Text(), nullable=False),
        sa.Column("body", JSONB, nullable=False),
        sa.Column("update_time", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "database", "collection_group", "field_path", name="uq_firestore_field_configs"
        ),
    )
    op.create_table(
        "firestore_operations",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("database", sa.Text(), nullable=False),
        sa.Column("body", JSONB, nullable=False),
        sa.Column("create_time", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("name", name="uq_firestore_operations_name"),
    )
    op.create_index(
        "ix_firestore_operations_database", "firestore_operations", ["database", "create_time"]
    )


def _bigtable_more() -> None:
    op.create_table(
        "bigtable_policies",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("resource", sa.Text(), nullable=False),
        sa.Column("policy", JSONB, nullable=False),
        sa.Column("etag", sa.Text(), nullable=False),
        sa.UniqueConstraint("resource", name="uq_bigtable_policies"),
    )
    op.create_table(
        "bigtable_copies",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("instance_id", sa.BigInteger(), nullable=False),
        sa.Column("source_table", sa.Text(), nullable=False),
        sa.Column("table_json", JSONB, nullable=False),
        sa.Column("create_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expire_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("state", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["instance_id"], ["bigtable_instances.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("kind", "name", name="uq_bigtable_copies"),
    )
    op.create_table(
        "bigtable_copy_cells",
        sa.Column("copy_id", sa.BigInteger(), primary_key=True),
        sa.Column("row_key", sa.LargeBinary(), primary_key=True),
        sa.Column("family", sa.Text(), primary_key=True),
        sa.Column("qualifier", sa.LargeBinary(), primary_key=True),
        sa.Column("ts", sa.BigInteger(), primary_key=True),
        sa.Column("value", sa.LargeBinary(), nullable=False),
        sa.Column("labels", JSONB, nullable=False),
        sa.ForeignKeyConstraint(["copy_id"], ["bigtable_copies.id"], ondelete="CASCADE"),
    )
    op.create_table(
        "bigtable_schema_bundles",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("table_id", sa.BigInteger(), nullable=False),
        sa.Column("bundle_id", sa.Text(), nullable=False),
        sa.Column("proto", sa.LargeBinary(), nullable=False),
        sa.Column("etag", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["table_id"], ["bigtable_tables.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("table_id", "bundle_id", name="uq_bigtable_bundles"),
    )
    op.create_table(
        "bigtable_views",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("instance_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("view_id", sa.Text(), nullable=False),
        sa.Column("body", JSONB, nullable=False),
        sa.Column("etag", sa.Text(), nullable=False),
        sa.Column("deletion_protection", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["instance_id"], ["bigtable_instances.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("instance_id", "kind", "view_id", name="uq_bigtable_views"),
    )


def _oracle_nosql() -> None:
    op.create_table(
        "nosql_tables",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("compartment_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("ddl", sa.String(), nullable=False),
        sa.Column("schema", JSONB, server_default=EMPTY_OBJECT, nullable=False),
        sa.Column("limits", JSONB, server_default=EMPTY_OBJECT, nullable=False),
        sa.Column("lifecycle_state", sa.String(), server_default="ACTIVE", nullable=False),
        sa.Column("freeform_tags", JSONB, server_default=EMPTY_OBJECT, nullable=False),
        sa.Column("defined_tags", JSONB, server_default=EMPTY_OBJECT, nullable=False),
        _stamp("created_at"),
        _stamp("updated_at"),
        sa.UniqueConstraint("compartment_id", "name"),
    )
    op.create_table(
        "nosql_indexes",
        _id(),
        sa.Column("table_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("keys", JSONB, server_default=EMPTY_LIST, nullable=False),
        sa.Column("lifecycle_state", sa.String(), server_default="ACTIVE", nullable=False),
        _stamp("created_at"),
        sa.ForeignKeyConstraint(["table_id"], ["nosql_tables.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("table_id", "name"),
    )
    op.create_index("ix_nosql_indexes_table_id", "nosql_indexes", ["table_id"])
    op.create_table(
        "nosql_rows",
        _id(),
        sa.Column("table_id", sa.String(), nullable=False),
        sa.Column("pkey", sa.String(), nullable=False),
        sa.Column("value", JSONB, nullable=False),
        sa.Column("version", sa.BigInteger(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        _stamp("updated_at"),
        sa.ForeignKeyConstraint(["table_id"], ["nosql_tables.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("table_id", "pkey"),
    )
    op.create_index("ix_nosql_rows_table_id", "nosql_rows", ["table_id"])
    op.create_table(
        "nosql_work_requests",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("compartment_id", sa.String(), nullable=False),
        sa.Column("operation", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("resources", JSONB, server_default=EMPTY_LIST, nullable=False),
        sa.Column("errors", JSONB, server_default=EMPTY_LIST, nullable=False),
        sa.Column("logs", JSONB, server_default=EMPTY_LIST, nullable=False),
        _stamp("accepted_at"),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )


def _dynamo_files() -> None:
    op.create_table(
        "dynamo_exports",
        _id(),
        sa.Column("arn", sa.Text(), nullable=False, unique=True),
        sa.Column("table_name", sa.Text(), nullable=False),
        sa.Column("table_arn", sa.Text(), nullable=False),
        sa.Column("bucket", sa.String(63), nullable=False),
        sa.Column("prefix", sa.Text(), server_default="", nullable=False),
        sa.Column("manifest_key", sa.Text(), nullable=False),
        sa.Column("export_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("item_count", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("status", sa.String(16), server_default="COMPLETED", nullable=False),
        sa.Column("client_token", sa.String(64), nullable=True),
        _stamp("started_at"),
        _stamp("ended_at"),
        sa.UniqueConstraint("table_name", "client_token"),
    )
    op.create_index("ix_dynamo_exports_table_name", "dynamo_exports", ["table_name"])
    op.create_table(
        "dynamo_imports",
        _id(),
        sa.Column("arn", sa.Text(), nullable=False, unique=True),
        sa.Column("table_name", sa.Text(), nullable=False),
        sa.Column("table_arn", sa.Text(), nullable=False),
        sa.Column("bucket", sa.String(63), nullable=False),
        sa.Column("prefix", sa.Text(), server_default="", nullable=False),
        sa.Column("input_format", sa.String(16), nullable=False),
        sa.Column("compression", sa.String(8), nullable=False),
        sa.Column("item_count", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("status", sa.String(16), server_default="COMPLETED", nullable=False),
        sa.Column("client_token", sa.String(64), nullable=True),
        _stamp("started_at"),
        _stamp("ended_at"),
        sa.UniqueConstraint("table_name", "client_token"),
    )
    op.create_index("ix_dynamo_imports_table_name", "dynamo_imports", ["table_name"])


def _firestore_backups() -> None:
    op.create_table(
        "firestore_backup_schedules",
        _id(),
        sa.Column("database", sa.Text(), nullable=False),
        sa.Column("schedule_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("body", JSONB, nullable=False),
        sa.Column("create_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("update_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_run", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("database", "schedule_id", name="uq_firestore_backup_schedules_id"),
        sa.UniqueConstraint("database", "kind", name="uq_firestore_backup_schedules_kind"),
    )
    op.create_table(
        "firestore_backups",
        _id(),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("database", sa.Text(), nullable=False),
        sa.Column("database_uid", sa.Text(), nullable=False),
        sa.Column("location", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("schedule_id", sa.Text(), nullable=False),
        sa.Column("snapshot_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expire_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("document_count", sa.BigInteger(), nullable=False),
        sa.Column("index_count", sa.BigInteger(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("body", JSONB, nullable=False),
        sa.UniqueConstraint("name", name="uq_firestore_backups_name"),
    )
    op.create_index(
        "ix_firestore_backups_database", "firestore_backups", ["database", "snapshot_time"]
    )
    op.create_index("ix_firestore_backups_expire", "firestore_backups", ["expire_time"])
    op.create_table(
        "firestore_backup_documents",
        sa.Column("backup_id", sa.BigInteger(), primary_key=True),
        sa.Column("name", sa.Text(), primary_key=True),
        sa.Column("collection", sa.Text(), nullable=False),
        sa.Column("collection_id", sa.Text(), nullable=False),
        sa.Column("fields", JSONB, nullable=False),
        sa.Column("create_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("update_time", sa.DateTime(timezone=True), nullable=False),
        _fk("backup_id", "firestore_backups.id"),
    )
    op.create_index(
        "ix_firestore_backup_documents_group",
        "firestore_backup_documents",
        ["backup_id", "collection_id"],
    )
    op.create_table(
        "firestore_backup_indexes",
        sa.Column("backup_id", sa.BigInteger(), primary_key=True),
        sa.Column("collection_group", sa.Text(), primary_key=True),
        sa.Column("index_id", sa.Text(), primary_key=True),
        sa.Column("shape", sa.Text(), nullable=False),
        sa.Column("body", JSONB, nullable=False),
        sa.Column("create_time", sa.DateTime(timezone=True), nullable=False),
        _fk("backup_id", "firestore_backups.id"),
    )
    op.create_table(
        "firestore_backup_fields",
        sa.Column("backup_id", sa.BigInteger(), primary_key=True),
        sa.Column("collection_group", sa.Text(), primary_key=True),
        sa.Column("field_path", sa.Text(), primary_key=True),
        sa.Column("body", JSONB, nullable=False),
        sa.Column("update_time", sa.DateTime(timezone=True), nullable=False),
        _fk("backup_id", "firestore_backups.id"),
    )


def upgrade() -> None:
    _dynamo_tables()
    _dynamo_indexes()
    _dynamo_items()
    _dynamo_index_items()
    _dynamo_changes_and_streams()
    _dynamo_tokens_and_backups()
    _azure_tables()
    _azure_cosmos()
    _firestore()
    _bigtable_admin()
    _firestore_admin()
    _bigtable_more()
    _oracle_nosql()
    _dynamo_files()
    _firestore_backups()
    op.add_column("cloud_keys", sa.Column("table_prefix", sa.String(), nullable=True))


DROP_ORDER = (
    "firestore_backup_fields",
    "firestore_backup_indexes",
    "firestore_backup_documents",
    "firestore_backups",
    "firestore_backup_schedules",
    "dynamo_exports",
    "dynamo_imports",
    "bigtable_copy_cells",
    "bigtable_copies",
    "bigtable_schema_bundles",
    "bigtable_views",
    "bigtable_policies",
    "firestore_operations",
    "firestore_field_configs",
    "firestore_indexes",
    "firestore_databases",
    "nosql_work_requests",
    "nosql_rows",
    "nosql_indexes",
    "nosql_tables",
    "bigtable_cells",
    "bigtable_change_log",
    "bigtable_tables",
    "bigtable_app_profiles",
    "bigtable_clusters",
    "bigtable_instances",
    "firestore_transaction_reads",
    "firestore_transactions",
    "firestore_documents",
    "azure_cosmos_permissions",
    "azure_cosmos_users",
    "azure_cosmos_unique_keys",
    "azure_cosmos_items",
    "azure_cosmos_containers",
    "azure_cosmos_databases",
    "azure_entities",
    "azure_tables",
    "dynamo_backup_items",
    "dynamo_backups",
    "dynamo_tokens",
    "dynamo_stream_records",
    "dynamo_streams",
    "dynamo_item_changes",
    "dynamo_index_items",
    "dynamo_items",
    "dynamo_indexes",
    "dynamo_tables",
)


def downgrade() -> None:
    op.drop_column("cloud_keys", "table_prefix")
    for name in DROP_ORDER:
        op.drop_table(name)
