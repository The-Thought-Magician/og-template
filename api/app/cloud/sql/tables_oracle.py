"""Tables of Oracle's SQL part. They are named `oracle_sql_*` so no other cloud's SQL rows share
them.

An instance row is either an Autonomous Database (`kind` "autonomous") or an OCI Cache cluster
(`kind` "cluster"). Its row number is the number in its OCID, and its container and volume are named
from that number. Rows of a deleted instance stay, in state TERMINATED or DELETED, as the cloud
keeps them.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Identity, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class OracleSqlInstance(Base):
    __tablename__ = "oracle_sql_instances"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    kind: Mapped[str]
    # The compartment id, as the caller sent it. Empty if none was given.
    scope: Mapped[str] = mapped_column(server_default=text("''"))
    name: Mapped[str]
    state: Mapped[str]
    # Sizes, engine, workload, tags, attached users and config set. Never a password.
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # The Docker container id and its volume name, set while the container exists.
    container: Mapped[str | None]
    volume: Mapped[str | None]
    # The host port on 127.0.0.1 reserved for this instance. Unique, so no two share one.
    host_port: Mapped[int | None] = mapped_column(unique=True)
    # The admin password, encrypted with CLOUD_SECRET. NULL once the instance is removed.
    admin_sealed: Mapped[bytes | None]
    deleted_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class SqlCacheUser(Base):
    __tablename__ = "oracle_sql_cache_users"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    scope: Mapped[str] = mapped_column(server_default=text("''"))
    name: Mapped[str]
    state: Mapped[str]
    # The description, the ACL rules, ON or OFF, and the SHA-256 hashes of the passwords.
    # The plain password is never sent to us, so it is never stored. A name is unique among
    # the live rows only (the code checks it), so a deleted name can be taken again.
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    deleted_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class SqlConfigSet(Base):
    __tablename__ = "oracle_sql_config_sets"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    scope: Mapped[str] = mapped_column(server_default=text("''"))
    name: Mapped[str]
    state: Mapped[str]
    # The engine version, the description, and the parameters as key and value text.
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    deleted_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class SqlWorkRequest(Base):
    """One row per change. Each change finishes when it is answered, so a work request is
    SUCCEEDED."""

    __tablename__ = "oracle_sql_work_requests"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    scope: Mapped[str] = mapped_column(server_default=text("''"))
    operation: Mapped[str]
    # The OCID of the resource the change was made to.
    resource: Mapped[str]
    status: Mapped[str] = mapped_column(server_default=text("'SUCCEEDED'"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class OracleSqlBackup(Base):
    """One backup of an Autonomous Database: a `pg_dump -Fc` file in the database's backup volume.

    The file is named from the row number, so no client text is ever a file name. `kind` is FULL
    or LONGTERM, as the cloud names them. Rows of a removed database are kept, in state DELETED.
    """

    __tablename__ = "oracle_sql_backups"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    scope: Mapped[str] = mapped_column(server_default=text("''"))
    name: Mapped[str]
    database_id: Mapped[int] = mapped_column(BigInteger)
    db_name: Mapped[str]
    kind: Mapped[str]
    state: Mapped[str]
    retention_days: Mapped[int | None]
    file: Mapped[str | None]
    volume: Mapped[str | None]
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    time_started: Mapped[datetime | None]
    time_ended: Mapped[datetime | None]
    deleted_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())
