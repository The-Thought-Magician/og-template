"""Tables of the Google Cloud SQL and Memorystore calls, on the app's `Base`.

One row of `sql_instances` is one instance, of either service. The root password is kept
encrypted with the server's secret, because the server must log in to the container with it.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    ForeignKey,
    Identity,
    Integer,
    LargeBinary,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class SqlInstance(Base):
    """An instance of Cloud SQL (`service` cloud-sql, a Postgres) or Memorystore (memorystore, a
    Valkey). `phase` is our own state; the API shows it as the cloud's state name."""

    __tablename__ = "sql_instances"
    __table_args__ = (UniqueConstraint("service", "project", "region", "name"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    service: Mapped[str]
    project: Mapped[str]
    region: Mapped[str]
    name: Mapped[str]
    engine: Mapped[str]
    version: Mapped[str]
    # creating, starting, running, stopped, restoring, failed or deleting.
    phase: Mapped[str]
    # The settings as the caller sent them, checked, in the cloud's field names.
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # The root password, encrypted with the server's secret.
    secret: Mapped[bytes | None] = mapped_column(LargeBinary)
    container_id: Mapped[str | None]
    host_port: Mapped[int | None] = mapped_column(Integer, unique=True)
    # The file in the backups folder that the next start restores, or None.
    pending: Mapped[str | None]
    error: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class SqlDatabase(Base):
    __tablename__ = "sql_databases"
    __table_args__ = (UniqueConstraint("instance_id", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    instance_id: Mapped[str] = mapped_column(
        ForeignKey("sql_instances.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str]
    charset: Mapped[str] = mapped_column(server_default=text("'UTF8'"))
    collation: Mapped[str] = mapped_column("collation", quote=True, server_default=text("''"))


class SqlUser(Base):
    __tablename__ = "sql_users"
    __table_args__ = (UniqueConstraint("instance_id", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    instance_id: Mapped[str] = mapped_column(
        ForeignKey("sql_instances.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str]


class SqlBackup(Base):
    """A logical dump (pg_dumpall) of a Cloud SQL instance, kept in its backups folder. `secret`
    is the root password of that time, so a restore brings back the password it had."""

    __tablename__ = "sql_backups"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    instance_id: Mapped[str] = mapped_column(
        ForeignKey("sql_instances.id", ondelete="CASCADE"), index=True
    )
    # enqueued, running, successful, failed or deleted.
    status: Mapped[str]
    kind: Mapped[str] = mapped_column(server_default=text("'ON_DEMAND'"))
    description: Mapped[str] = mapped_column(server_default=text("''"))
    secret: Mapped[bytes | None] = mapped_column(LargeBinary)
    started_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class SqlOperation(Base):
    """An operation the caller can read back: the cloud's own operation names and types."""

    __tablename__ = "sql_operations"

    id: Mapped[str] = mapped_column(primary_key=True)
    service: Mapped[str]
    project: Mapped[str]
    region: Mapped[str] = mapped_column(server_default=text("''"))
    op_type: Mapped[str]
    target: Mapped[str]
    # RUNNING or DONE, as Cloud SQL names them.
    status: Mapped[str]
    error: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    ended_at: Mapped[datetime | None]
