"""Tables of the SQL calls of RDS and ElastiCache, on `Base` of app.models.

`kind` is "rds" (a Postgres database) or "elasticache" (a Valkey cache). Names are unique per kind.
Passwords are stored encrypted with CLOUD_SECRET, as the access keys are; the server needs them
to start a container, and Amazon never shows them again.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Identity, LargeBinary, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class CloudSqlInstance(Base):
    """A database (kind rds) or a cache (kind elasticache), run as one container with its volume."""

    __tablename__ = "cloud_sql_instances"
    __table_args__ = (UniqueConstraint("kind", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    kind: Mapped[str]
    name: Mapped[str]
    engine: Mapped[str]
    engine_version: Mapped[str]
    # The size name, such as db.t3.micro or cache.t3.micro. It sets the container's memory.
    instance_class: Mapped[str]
    # Postgres only: the size the owner asked for. It is kept; the volume is not capped by it.
    storage_gb: Mapped[int | None]
    master_user: Mapped[str | None]
    # Postgres only: the database made at first start. NULL means `postgres`.
    db_name: Mapped[str | None]
    # Encrypted master password (Postgres) or the cache's AuthToken (Valkey). NULL if none.
    secret: Mapped[str | None]
    parameter_group: Mapped[str | None]
    parameters: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # creating, available, stopped, deleting, failed, rebooting or modifying, as Amazon names them.
    status: Mapped[str]
    container_id: Mapped[str | None]
    volume: Mapped[str | None]
    # The host port on 127.0.0.1 that the endpoint shows, from the port range.
    port: Mapped[int]
    # Postgres: the snapshot a new database is restored from, until the restore is done.
    pending_restore: Mapped[str | None]
    tags: Mapped[dict[str, str]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudSqlSnapshot(Base):
    """A copy of an instance's data. A Postgres one is a `pg_dump -Fc` file in the backup volume of
    its source (`volume`, named `file`). `data` is for the RDB file of a cache, which is refused."""

    __tablename__ = "cloud_sql_snapshots"
    __table_args__ = (UniqueConstraint("kind", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    kind: Mapped[str]
    name: Mapped[str]
    # The instance it was taken from. The snapshot stays when the instance is deleted.
    source: Mapped[str]
    engine: Mapped[str]
    engine_version: Mapped[str]
    instance_class: Mapped[str]
    storage_gb: Mapped[int | None]
    # Postgres: the master user, database and sealed password, so a restore keeps the credentials.
    master_user: Mapped[str | None]
    db_name: Mapped[str | None]
    secret: Mapped[str | None]
    data: Mapped[bytes | None] = mapped_column(LargeBinary)
    # Postgres: the backup volume of the source and the file in it, and the file's size in bytes.
    volume: Mapped[str | None]
    file: Mapped[str | None]
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(server_default=text("'available'"))
    tags: Mapped[dict[str, str]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudSqlParameterGroup(Base):
    """A named set of engine settings. An instance that uses it takes them at its next start."""

    __tablename__ = "cloud_sql_parameter_groups"
    __table_args__ = (UniqueConstraint("kind", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    kind: Mapped[str]
    name: Mapped[str]
    family: Mapped[str]
    description: Mapped[str]
    parameters: Mapped[dict[str, str]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    tags: Mapped[dict[str, str]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
