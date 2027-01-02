"""Rows of Azure Table Storage and of Cosmos DB for NoSQL, kept in our own Postgres.

Every row names its account, so one server can hold several accounts. Table entities keep their
properties as `{name: [type, value]}` in the wire form, so that a value reads back with the type
it was written with. Cosmos items keep the whole document, and `lsn` orders them for the change
feed: a container's `lsn` counter is raised under a row lock, so parallel writers get distinct,
ordered numbers.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Index, Integer, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class AzureTable(Base):
    """A table of Table Storage. `acl` holds the stored access policies, at most five."""

    __tablename__ = "azure_tables"

    account: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(primary_key=True)
    acl: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AzureEntity(Base):
    """An entity. `props` maps each property name to `[type, value]`, as the wire form has them."""

    __tablename__ = "azure_entities"
    __table_args__ = (Index("azure_entities_table", "account", "table_name"),)

    account: Mapped[str] = mapped_column(primary_key=True)
    table_name: Mapped[str] = mapped_column(primary_key=True)
    # The keys are compared as their UTF-8 bytes, so the column sorts in the "C" collation.
    partition_key: Mapped[str] = mapped_column(String(collation="C"), primary_key=True)
    row_key: Mapped[str] = mapped_column(String(collation="C"), primary_key=True)
    # The server's Timestamp. Each write sets a later one, and the ETag is made from it.
    stamp: Mapped[datetime]
    props: Mapped[dict[str, list[Any]]] = mapped_column(JSONB)


class AzureDatabase(Base):
    """A Cosmos database. Its `rid` is the resource id the SDK keeps."""

    __tablename__ = "azure_cosmos_databases"

    account: Mapped[str] = mapped_column(primary_key=True)
    id: Mapped[str] = mapped_column(primary_key=True)
    rid: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AzureContainer(Base):
    """A Cosmos container. `lsn` is the last change number given out; `offer` is its throughput."""

    __tablename__ = "azure_cosmos_containers"

    account: Mapped[str] = mapped_column(primary_key=True)
    database: Mapped[str] = mapped_column(primary_key=True)
    id: Mapped[str] = mapped_column(primary_key=True)
    rid: Mapped[str]
    # The partition key paths, such as ["/pk"]. Cosmos keeps one or, for a hierarchical key, two or
    # three.
    paths: Mapped[list[str]] = mapped_column(JSONB)
    indexing: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    default_ttl: Mapped[int | None] = mapped_column(Integer)
    offer: Mapped[int] = mapped_column(Integer, server_default=text("400"))
    offer_rid: Mapped[str]
    lsn: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    # Unique key constraints: each is a list of paths, at most 10 constraints and 16 paths.
    unique_keys: Mapped[list[list[str]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))


class AzureItem(Base):
    """A document. `pk` is the partition key value as canonical JSON, so it compares exactly."""

    __tablename__ = "azure_cosmos_items"
    __table_args__ = (Index("azure_cosmos_items_feed", "account", "database", "container", "lsn"),)

    account: Mapped[str] = mapped_column(primary_key=True)
    database: Mapped[str] = mapped_column(primary_key=True)
    container: Mapped[str] = mapped_column(primary_key=True)
    # The partition key is part of the key: Cosmos allows one id in several partitions.
    pk: Mapped[str] = mapped_column(primary_key=True)
    id: Mapped[str] = mapped_column(primary_key=True)
    doc: Mapped[dict[str, Any]] = mapped_column(JSONB)
    lsn: Mapped[int] = mapped_column(BigInteger)


class AzureUser(Base):
    """A Cosmos user of a database. Its permissions are made into resource tokens."""

    __tablename__ = "azure_cosmos_users"

    account: Mapped[str] = mapped_column(primary_key=True)
    database: Mapped[str] = mapped_column(primary_key=True)
    id: Mapped[str] = mapped_column(primary_key=True)
    rid: Mapped[str]


class AzureUserPermission(Base):
    """A permission of a user: `mode` is Read or All, and `resource` is a link like
    dbs/d/colls/c."""

    __tablename__ = "azure_cosmos_permissions"

    account: Mapped[str] = mapped_column(primary_key=True)
    database: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(primary_key=True)
    id: Mapped[str] = mapped_column(primary_key=True)
    rid: Mapped[str]
    mode: Mapped[str]
    resource: Mapped[str]


class AzureUniqueKey(Base):
    """One value of a unique key constraint of a document. Values are stored as SHA-256 digests,
    so the index stays small whatever the size of the value. One value belongs to one document."""

    __tablename__ = "azure_cosmos_unique_keys"
    __table_args__ = (
        Index(
            "azure_cosmos_unique_value",
            "account",
            "database",
            "container",
            "constraint_no",
            "pk_hash",
            "value_hash",
            unique=True,
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    account: Mapped[str]
    database: Mapped[str]
    container: Mapped[str]
    constraint_no: Mapped[int] = mapped_column(Integer)
    pk_hash: Mapped[str] = mapped_column(String(64))
    value_hash: Mapped[str] = mapped_column(String(64))
    # The partition key value as canonical JSON, with the document id that holds the value.
    pk: Mapped[str]
    item_id: Mapped[str]
