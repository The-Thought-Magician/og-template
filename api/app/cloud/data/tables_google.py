"""Tables of Google's Firestore and Bigtable data services, on the app's Base.

Documents keep their fields in the JSON form the API sends, normalized once, so the stored rows
and the answers have the same shape. Cells keep their bytes as bytes. Keys are short texts or
bytes; a key is never put in SQL text, only passed as a parameter.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class FirestoreDocument(Base):
    """One document. `name` is the full path; `collection` is the path of its collection."""

    __tablename__ = "firestore_documents"
    __table_args__ = (
        UniqueConstraint("database", "name", name="uq_firestore_documents_name"),
        Index("ix_firestore_documents_collection", "database", "collection", "name"),
        Index("ix_firestore_documents_group", "database", "collection_id", "name"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    database: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    collection: Mapped[str] = mapped_column(Text)
    collection_id: Mapped[str] = mapped_column(Text)
    fields: Mapped[dict[str, Any]] = mapped_column(JSONB)
    create_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    update_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FirestoreTransaction(Base):
    """An open transaction. A read-write one ends at its commit or its rollback."""

    __tablename__ = "firestore_transactions"

    id: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    database: Mapped[str] = mapped_column(Text)
    read_only: Mapped[bool] = mapped_column(Boolean)
    started: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_used: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FirestoreTransactionRead(Base):
    """A document a read-write transaction read, with the update time it had then.
    A missing document is kept with no update time."""

    __tablename__ = "firestore_transaction_reads"

    transaction_id: Mapped[bytes] = mapped_column(
        LargeBinary,
        ForeignKey("firestore_transactions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    name: Mapped[str] = mapped_column(Text, primary_key=True)
    update_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BigtableInstance(Base):
    __tablename__ = "bigtable_instances"
    __table_args__ = (UniqueConstraint("project", "instance_id", name="uq_bigtable_instances"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project: Mapped[str] = mapped_column(Text)
    instance_id: Mapped[str] = mapped_column(Text)
    display_name: Mapped[str] = mapped_column(Text)
    type_: Mapped[str] = mapped_column(Text, default="PRODUCTION")
    edition: Mapped[str] = mapped_column(Text, default="EDITION_UNSPECIFIED")
    labels: Mapped[dict[str, str]] = mapped_column(JSONB, default=dict)
    tags: Mapped[dict[str, str]] = mapped_column(JSONB, default=dict)
    create_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class BigtableCluster(Base):
    __tablename__ = "bigtable_clusters"
    __table_args__ = (UniqueConstraint("instance_id", "cluster_id", name="uq_bigtable_clusters"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    instance_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("bigtable_instances.id", ondelete="CASCADE")
    )
    cluster_id: Mapped[str] = mapped_column(Text)
    location: Mapped[str] = mapped_column(Text)
    serve_nodes: Mapped[int] = mapped_column(Integer)
    node_scaling_factor: Mapped[str] = mapped_column(Text, default="NODE_SCALING_FACTOR_1X")
    default_storage_type: Mapped[str] = mapped_column(Text, default="SSD")
    encryption: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)


class BigtableAppProfile(Base):
    __tablename__ = "bigtable_app_profiles"
    __table_args__ = (UniqueConstraint("instance_id", "profile_id", name="uq_bigtable_profiles"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    instance_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("bigtable_instances.id", ondelete="CASCADE")
    )
    profile_id: Mapped[str] = mapped_column(Text)
    etag: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text, default="")
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class BigtableTable(Base):
    """A table. `column_families` maps each family id to its GC rule and value type, as sent."""

    __tablename__ = "bigtable_tables"
    __table_args__ = (UniqueConstraint("instance_id", "table_id", name="uq_bigtable_tables"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    instance_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("bigtable_instances.id", ondelete="CASCADE")
    )
    table_id: Mapped[str] = mapped_column(Text)
    granularity: Mapped[str] = mapped_column(Text, default="MILLIS")
    column_families: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    deletion_protection: Mapped[bool] = mapped_column(Boolean, default=False)
    create_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Set when the table is deleted; its cells stay until 7 days pass, so UndeleteTable can bring it
    # back.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Kept micros of the change log; None means the table has no change stream.
    change_stream_retention: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class BigtableCell(Base):
    """One version of one cell. The key is the row, family, qualifier and time, so a row's
    cells come back in key order and one cell never repeats."""

    __tablename__ = "bigtable_cells"

    table_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("bigtable_tables.id", ondelete="CASCADE"), primary_key=True
    )
    row_key: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    family: Mapped[str] = mapped_column(Text, primary_key=True)
    qualifier: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    ts: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    value: Mapped[bytes] = mapped_column(LargeBinary, default=b"")
    labels: Mapped[list[str]] = mapped_column(JSONB, default=list)


class BigtableChangeLog(Base):
    """One write to a table that has a change stream: the row and the mutations as applied, in
    the order they were applied. `id` orders the log, and a continuation token is an `id`."""

    __tablename__ = "bigtable_change_log"
    __table_args__ = (Index("ix_bigtable_change_log_table", "table_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    table_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("bigtable_tables.id", ondelete="CASCADE")
    )
    commit_ts: Mapped[int] = mapped_column(BigInteger)
    row_key: Mapped[bytes] = mapped_column(LargeBinary)
    mutations: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)


class FirestoreDatabaseRow(Base):
    """A database of a project, as the admin calls made it. `body` is the resource as sent, with
    the output fields the server sets (name, uid, times, etag)."""

    __tablename__ = "firestore_databases"
    __table_args__ = (UniqueConstraint("project", "database_id", name="uq_firestore_databases"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project: Mapped[str] = mapped_column(Text)
    database_id: Mapped[str] = mapped_column(Text)
    body: Mapped[dict[str, Any]] = mapped_column(JSONB)
    etag: Mapped[str] = mapped_column(Text)
    create_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    update_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FirestoreIndex(Base):
    """A composite index of a collection group. `shape` is the canonical text of its definition,
    so that a second index with the same definition is refused."""

    __tablename__ = "firestore_indexes"
    __table_args__ = (
        UniqueConstraint("database", "collection_group", "index_id", name="uq_firestore_indexes"),
        Index("ix_firestore_indexes_shape", "database", "collection_group", "shape"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    database: Mapped[str] = mapped_column(Text)
    collection_group: Mapped[str] = mapped_column(Text)
    index_id: Mapped[str] = mapped_column(Text)
    shape: Mapped[str] = mapped_column(Text)
    body: Mapped[dict[str, Any]] = mapped_column(JSONB)
    create_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FirestoreFieldConfig(Base):
    """The index and TTL settings a field was given. A field with no row has the defaults."""

    __tablename__ = "firestore_field_configs"
    __table_args__ = (
        UniqueConstraint(
            "database", "collection_group", "field_path", name="uq_firestore_field_configs"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    database: Mapped[str] = mapped_column(Text)
    collection_group: Mapped[str] = mapped_column(Text)
    field_path: Mapped[str] = mapped_column(Text)
    body: Mapped[dict[str, Any]] = mapped_column(JSONB)
    update_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FirestoreOperation(Base):
    """A long-running admin call. `body` is the Operation as the client reads it."""

    __tablename__ = "firestore_operations"
    __table_args__ = (
        UniqueConstraint("name", name="uq_firestore_operations_name"),
        Index("ix_firestore_operations_database", "database", "create_time"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(Text)
    database: Mapped[str] = mapped_column(Text)
    body: Mapped[dict[str, Any]] = mapped_column(JSONB)
    create_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class BigtablePolicy(Base):
    """The access policy of an instance or a table, as the admin calls set it."""

    __tablename__ = "bigtable_policies"
    __table_args__ = (UniqueConstraint("resource", name="uq_bigtable_policies"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    resource: Mapped[str] = mapped_column(Text)
    policy: Mapped[dict[str, Any]] = mapped_column(JSONB)
    etag: Mapped[str] = mapped_column(Text)


class BigtableCopy(Base):
    """A snapshot or a backup: a copy of a table's cells at one time. `kind` is "snapshot" or
    "backup"; `name` is the full resource name the client uses."""

    __tablename__ = "bigtable_copies"
    __table_args__ = (UniqueConstraint("kind", "name", name="uq_bigtable_copies"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    instance_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("bigtable_instances.id", ondelete="CASCADE")
    )
    source_table: Mapped[str] = mapped_column(Text)
    table_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    create_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expire_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    state: Mapped[str] = mapped_column(Text, default="READY")


class BigtableCopyCell(Base):
    """One cell version of a snapshot or backup, with the key of the cell in the table."""

    __tablename__ = "bigtable_copy_cells"

    copy_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("bigtable_copies.id", ondelete="CASCADE"), primary_key=True
    )
    row_key: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    family: Mapped[str] = mapped_column(Text, primary_key=True)
    qualifier: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    ts: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    value: Mapped[bytes] = mapped_column(LargeBinary, default=b"")
    labels: Mapped[list[str]] = mapped_column(JSONB, default=list)


class BigtableSchemaBundle(Base):
    """A schema bundle of a table: its protocol buffer descriptor bytes, kept as sent."""

    __tablename__ = "bigtable_schema_bundles"
    __table_args__ = (UniqueConstraint("table_id", "bundle_id", name="uq_bigtable_bundles"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    table_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("bigtable_tables.id", ondelete="CASCADE")
    )
    bundle_id: Mapped[str] = mapped_column(Text)
    proto: Mapped[bytes] = mapped_column(LargeBinary)
    etag: Mapped[str] = mapped_column(Text)


class BigtableView(Base):
    """An authorized, logical or materialized view. `body` is the view as sent; an authorized view
    names its table in it, the other two keep their query text."""

    __tablename__ = "bigtable_views"
    __table_args__ = (UniqueConstraint("instance_id", "kind", "view_id", name="uq_bigtable_views"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    instance_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("bigtable_instances.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(Text)
    view_id: Mapped[str] = mapped_column(Text)
    body: Mapped[dict[str, Any]] = mapped_column(JSONB)
    etag: Mapped[str] = mapped_column(Text)
    deletion_protection: Mapped[bool] = mapped_column(Boolean, default=False)
