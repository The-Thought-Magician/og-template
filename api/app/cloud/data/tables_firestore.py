"""Tables of Firestore backups, backup schedules and the copies they hold, on the app's Base.

A backup is a copy of a database's documents, composite indexes and field settings, made by a
schedule and kept in these tables for its retention. Cloning and restoring read the copy back
into a database of their own. The copy is not Google's storage: the backup names are ours.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class FirestoreBackupSchedule(Base):
    """A backup schedule of a database. `kind` is daily or weekly; a database has at most one of
    each. `body` is the schedule as sent (retention, and the recurrence)."""

    __tablename__ = "firestore_backup_schedules"
    __table_args__ = (
        UniqueConstraint("database", "schedule_id", name="uq_firestore_backup_schedules_id"),
        UniqueConstraint("database", "kind", name="uq_firestore_backup_schedules_kind"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    database: Mapped[str] = mapped_column(Text)
    schedule_id: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    body: Mapped[dict[str, Any]] = mapped_column(JSONB)
    create_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    update_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_run: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class FirestoreBackup(Base):
    """One backup: the database it copies, the moment of the copy, its expiry and its state. The
    database's settings as they were are kept in `body` under "database"."""

    __tablename__ = "firestore_backups"
    __table_args__ = (
        UniqueConstraint("name", name="uq_firestore_backups_name"),
        Index("ix_firestore_backups_database", "database", "snapshot_time"),
        Index("ix_firestore_backups_expire", "expire_time"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(Text)
    database: Mapped[str] = mapped_column(Text)
    database_uid: Mapped[str] = mapped_column(Text)
    location: Mapped[str] = mapped_column(Text)
    state: Mapped[str] = mapped_column(Text)
    schedule_id: Mapped[str] = mapped_column(Text)
    snapshot_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expire_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    document_count: Mapped[int] = mapped_column(BigInteger)
    index_count: Mapped[int] = mapped_column(BigInteger)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    body: Mapped[dict[str, Any]] = mapped_column(JSONB)


class FirestoreBackupDocument(Base):
    """A document as a backup kept it."""

    __tablename__ = "firestore_backup_documents"
    __table_args__ = (Index("ix_firestore_backup_documents_group", "backup_id", "collection_id"),)

    backup_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("firestore_backups.id", ondelete="CASCADE"), primary_key=True
    )
    name: Mapped[str] = mapped_column(Text, primary_key=True)
    collection: Mapped[str] = mapped_column(Text)
    collection_id: Mapped[str] = mapped_column(Text)
    fields: Mapped[dict[str, Any]] = mapped_column(JSONB)
    create_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    update_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FirestoreBackupIndex(Base):
    """A composite index as a backup kept it."""

    __tablename__ = "firestore_backup_indexes"

    backup_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("firestore_backups.id", ondelete="CASCADE"), primary_key=True
    )
    collection_group: Mapped[str] = mapped_column(Text, primary_key=True)
    index_id: Mapped[str] = mapped_column(Text, primary_key=True)
    shape: Mapped[str] = mapped_column(Text)
    body: Mapped[dict[str, Any]] = mapped_column(JSONB)
    create_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class FirestoreBackupField(Base):
    """A field's index and TTL settings as a backup kept them."""

    __tablename__ = "firestore_backup_fields"

    backup_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("firestore_backups.id", ondelete="CASCADE"), primary_key=True
    )
    collection_group: Mapped[str] = mapped_column(Text, primary_key=True)
    field_path: Mapped[str] = mapped_column(Text, primary_key=True)
    body: Mapped[dict[str, Any]] = mapped_column(JSONB)
    update_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
