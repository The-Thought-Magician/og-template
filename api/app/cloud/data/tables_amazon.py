"""The tables of the DynamoDB server, on the shared Base of app.models.

A table's items are rows of `dynamo_items`, keyed by the canonical text of the partition key
(`hk`) and of the sort key (`rk_key`), so each key is unique. The sort key is also kept in typed
columns (`rk_s` in C collation, `rk_n` as a numeric, `rk_b` as bytes), so Postgres orders the rows
the way DynamoDB orders them. Index rows (GSI and LSI) live in `dynamo_index_items`, one per base
item that has the index key; an index row is removed with its base row.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class DynamoTable(Base):
    """A table: its keys, indexes, settings and counts. Its name is unique per server."""

    __tablename__ = "dynamo_tables"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(Text, unique=True)
    table_id: Mapped[str] = mapped_column(String(36))
    status: Mapped[str] = mapped_column(String(32), server_default=text("'ACTIVE'"))
    key_schema: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb")
    )
    attribute_definitions: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb")
    )
    billing_mode: Mapped[str] = mapped_column(String(32), server_default=text("'PROVISIONED'"))
    provisioned: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    on_demand: Mapped[dict[str, Any] | None]
    # WarmThroughput as given: the two counts. Stored and shown, as on-demand throughput is.
    warm: Mapped[dict[str, Any] | None]
    table_class: Mapped[str] = mapped_column(String(32), server_default=text("'STANDARD'"))
    sse: Mapped[dict[str, Any] | None]
    deletion_protection: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # The stream of the table as the owner set it, and the label of the stream now running.
    stream_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    stream_view: Mapped[str | None] = mapped_column(String(32))
    stream_label: Mapped[str | None] = mapped_column(String(40))
    ttl_attribute: Mapped[str | None] = mapped_column(Text)
    ttl_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    pitr_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    pitr_days: Mapped[int] = mapped_column(Integer, server_default=text("35"))
    pitr_started: Mapped[datetime | None]
    tags: Mapped[dict[str, str]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    policy: Mapped[str | None] = mapped_column(Text)
    policy_revision: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class DynamoIndex(Base):
    """A global (GSI) or local (LSI) secondary index of a table."""

    __tablename__ = "dynamo_indexes"
    __table_args__ = (UniqueConstraint("table_id", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    table_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("dynamo_tables.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(3))
    key_schema: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb")
    )
    projection: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    provisioned: Mapped[dict[str, Any] | None]
    status: Mapped[str] = mapped_column(String(32), server_default=text("'ACTIVE'"))


class DynamoItem(Base):
    """One item. `attrs` is the whole item in DynamoDB's JSON form."""

    __tablename__ = "dynamo_items"
    __table_args__ = (
        UniqueConstraint("table_id", "hk", "rk_key"),
        Index("dynamo_items_sort_s", "table_id", "hk", "rk_s"),
        Index("dynamo_items_sort_n", "table_id", "hk", "rk_n"),
        Index("dynamo_items_sort_b", "table_id", "hk", "rk_b"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    table_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("dynamo_tables.id", ondelete="CASCADE")
    )
    hk: Mapped[str] = mapped_column(Text)
    rk_key: Mapped[str] = mapped_column(Text, server_default=text("''"))
    rk_s: Mapped[str | None] = mapped_column(Text(collation="C"))
    rk_n: Mapped[Decimal | None] = mapped_column(Numeric)
    rk_b: Mapped[bytes | None] = mapped_column(LargeBinary)
    attrs: Mapped[dict[str, Any]]
    size: Mapped[int] = mapped_column(Integer, server_default=text("0"))


class DynamoIndexItem(Base):
    """The entry of one base item in one index. The sort order is the index's own sort key,
    then the base key, so two entries with the same index key still have an order."""

    __tablename__ = "dynamo_index_items"
    __table_args__ = (
        UniqueConstraint("index_id", "base_id"),
        Index("dynamo_index_items_key", "index_id", "hk", "rk_s", "base_hk", "base_rk_key"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    index_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("dynamo_indexes.id", ondelete="CASCADE")
    )
    table_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("dynamo_tables.id", ondelete="CASCADE")
    )
    base_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("dynamo_items.id", ondelete="CASCADE"), index=True
    )
    hk: Mapped[str] = mapped_column(Text)
    base_hk: Mapped[str] = mapped_column(Text)
    base_rk_key: Mapped[str] = mapped_column(Text, server_default=text("''"))
    rk_s: Mapped[str | None] = mapped_column(Text(collation="C"))
    rk_n: Mapped[Decimal | None] = mapped_column(Numeric)
    rk_b: Mapped[bytes | None] = mapped_column(LargeBinary)
    projected: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))


class DynamoItemChange(Base):
    """The image of an item before each change, kept for point-in-time recovery. A NULL
    `before` means the item did not exist before the change."""

    __tablename__ = "dynamo_item_changes"
    __table_args__ = (Index("dynamo_item_changes_time", "table_id", "changed_at"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    table_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("dynamo_tables.id", ondelete="CASCADE")
    )
    hk: Mapped[str] = mapped_column(Text)
    rk_key: Mapped[str] = mapped_column(Text, server_default=text("''"))
    changed_at: Mapped[datetime]
    before: Mapped[dict[str, Any] | None]


class DynamoStream(Base):
    """One stream of a table, from the time it was enabled. Its label is its time."""

    __tablename__ = "dynamo_streams"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    table_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("dynamo_tables.id", ondelete="CASCADE"), index=True
    )
    label: Mapped[str] = mapped_column(String(40), unique=True)
    view_type: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), server_default=text("'ENABLED'"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class DynamoStreamRecord(Base):
    """One change in a stream. Its id is the sequence number, so order is the id's order."""

    __tablename__ = "dynamo_stream_records"
    __table_args__ = (Index("dynamo_stream_records_time", "stream_id", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    stream_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("dynamo_streams.id", ondelete="CASCADE")
    )
    event: Mapped[str] = mapped_column(String(8))
    keys: Mapped[dict[str, Any]]
    old_image: Mapped[dict[str, Any] | None]
    new_image: Mapped[dict[str, Any] | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    size: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    # True for a change the service makes itself, such as a TTL delete.
    service: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class DynamoToken(Base):
    """An idempotency token of a transactional call, kept for ten minutes after it completes."""

    __tablename__ = "dynamo_tokens"

    token: Mapped[str] = mapped_column(String(64), primary_key=True)
    cloud_key: Mapped[str] = mapped_column(String(128))
    payload: Mapped[str] = mapped_column(String(64))
    response: Mapped[dict[str, Any] | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class DynamoBackup(Base):
    """An on-demand backup: the table's definition at the time, and its item count."""

    __tablename__ = "dynamo_backups"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    arn: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text)
    table_name: Mapped[str] = mapped_column(Text, index=True)
    source_table_id: Mapped[str] = mapped_column(String(36))
    definition: Mapped[dict[str, Any]]
    item_count: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    size_bytes: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    status: Mapped[str] = mapped_column(String(16), server_default=text("'AVAILABLE'"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class DynamoBackupItem(Base):
    """One item inside a backup."""

    __tablename__ = "dynamo_backup_items"
    __table_args__ = (UniqueConstraint("backup_id", "hk", "rk_key"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    backup_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("dynamo_backups.id", ondelete="CASCADE"), index=True
    )
    hk: Mapped[str] = mapped_column(Text)
    rk_key: Mapped[str] = mapped_column(Text, server_default=text("''"))
    attrs: Mapped[dict[str, Any]]


class DynamoExport(Base):
    """A file export of a table. Its files sit in our own folder, not in Amazon S3."""

    __tablename__ = "dynamo_exports"
    __table_args__ = (UniqueConstraint("table_name", "client_token"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    arn: Mapped[str] = mapped_column(Text, unique=True)
    table_name: Mapped[str] = mapped_column(Text, index=True)
    table_arn: Mapped[str] = mapped_column(Text)
    bucket: Mapped[str] = mapped_column(String(63))
    # The S3Prefix as given, already checked to be plain folder names. Empty when none.
    prefix: Mapped[str] = mapped_column(Text, server_default=text("''"))
    # The export's own folder key under the prefix, such as AWSDynamoDB/<id>.
    manifest_key: Mapped[str] = mapped_column(Text)
    export_time: Mapped[datetime | None]
    item_count: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    size_bytes: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    status: Mapped[str] = mapped_column(String(16), server_default=text("'COMPLETED'"))
    client_token: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[datetime] = mapped_column(server_default=func.now())
    ended_at: Mapped[datetime] = mapped_column(server_default=func.now())


class DynamoImport(Base):
    """A file import into a new table, read from our own folder."""

    __tablename__ = "dynamo_imports"
    __table_args__ = (UniqueConstraint("table_name", "client_token"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    arn: Mapped[str] = mapped_column(Text, unique=True)
    table_name: Mapped[str] = mapped_column(Text, index=True)
    table_arn: Mapped[str] = mapped_column(Text)
    bucket: Mapped[str] = mapped_column(String(63))
    prefix: Mapped[str] = mapped_column(Text, server_default=text("''"))
    input_format: Mapped[str] = mapped_column(String(16))
    compression: Mapped[str] = mapped_column(String(8))
    item_count: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    size_bytes: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    status: Mapped[str] = mapped_column(String(16), server_default=text("'COMPLETED'"))
    client_token: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[datetime] = mapped_column(server_default=func.now())
    ended_at: Mapped[datetime] = mapped_column(server_default=func.now())
