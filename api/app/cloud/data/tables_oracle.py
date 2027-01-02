"""Postgres tables of Oracle NoSQL: tables, indexes, rows and work requests.

A row is one JSON value with its primary key written as canonical text, so one unique key covers
the lookups and the scans in key order. `version` grows with every write, and its text is the
etag the cloud's clients send back as `if-match`. Table rows are locked before any write to that
table, so two writers at once run one after the other and the conditions read the latest row.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, ForeignKey, Identity, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class NosqlTable(Base):
    """A table of the NoSQL service. `schema` is what the DDL said, parsed, so it is not read
    again as text. Its OCID is made from the id, so a table made through another cloud is not
    found here."""

    __tablename__ = "nosql_tables"
    __table_args__ = (UniqueConstraint("compartment_id", "name"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    compartment_id: Mapped[str]
    name: Mapped[str]
    ddl: Mapped[str]
    schema: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    limits: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    lifecycle_state: Mapped[str] = mapped_column(server_default=text("'ACTIVE'"))
    freeform_tags: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    defined_tags: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class NosqlIndex(Base):
    """An index on a JSON path or a column of one table, as the DDL named it."""

    __tablename__ = "nosql_indexes"
    __table_args__ = (UniqueConstraint("table_id", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    table_id: Mapped[str] = mapped_column(
        ForeignKey("nosql_tables.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str]
    keys: Mapped[list[dict[str, Any]]] = mapped_column(server_default=text("'[]'::jsonb"))
    lifecycle_state: Mapped[str] = mapped_column(server_default=text("'ACTIVE'"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class NosqlRow(Base):
    """One row. `pkey` is the primary key values as canonical JSON, in key order."""

    __tablename__ = "nosql_rows"
    __table_args__ = (UniqueConstraint("table_id", "pkey"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    table_id: Mapped[str] = mapped_column(
        ForeignKey("nosql_tables.id", ondelete="CASCADE"), index=True
    )
    pkey: Mapped[str]
    value: Mapped[dict[str, Any]]
    version: Mapped[int] = mapped_column(BigInteger)
    # When the row's time to live ends, or NULL for a row that stays.
    expires_at: Mapped[datetime | None]
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class NosqlWorkRequest(Base):
    """A change to a table or to the configuration, with its log and errors, as the cloud keeps
    them for a while. Retention is not confirmed, so rows are kept until the owner removes them."""

    __tablename__ = "nosql_work_requests"

    id: Mapped[str] = mapped_column(primary_key=True)
    compartment_id: Mapped[str]
    operation: Mapped[str]
    status: Mapped[str]
    resources: Mapped[list[dict[str, Any]]] = mapped_column(server_default=text("'[]'::jsonb"))
    errors: Mapped[list[dict[str, Any]]] = mapped_column(server_default=text("'[]'::jsonb"))
    logs: Mapped[list[dict[str, Any]]] = mapped_column(server_default=text("'[]'::jsonb"))
    accepted_at: Mapped[datetime] = mapped_column(server_default=func.now())
    finished_at: Mapped[datetime | None]
