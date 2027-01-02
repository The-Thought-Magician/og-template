"""Tables of the Azure part of the SQL service. Each instance is one container of the shared driver;
the rows keep what Azure's calls need to read back, and the container's id and volume name.
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import ForeignKey, LargeBinary, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class AzureSqlInstance(Base):
    """One Postgres server, Valkey cache or Managed Redis cluster made by Azure's calls."""

    __tablename__ = "azure_sql_instances"
    __table_args__ = (UniqueConstraint("kind", "subscription", "resource_group", "name"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    # "postgres", "redis" or "redis_enterprise".
    kind: Mapped[str]
    subscription: Mapped[str]
    resource_group: Mapped[str]
    name: Mapped[str]
    # Azure's state names: Ready, Stopped, Starting and so on.
    state: Mapped[str]
    # The host port of the container, on the loopback address only.
    port: Mapped[int] = mapped_column(unique=True)
    container_id: Mapped[str | None]
    volume: Mapped[str]
    memory_mb: Mapped[int]
    # The body as Azure sent it, with no secret in it, and the fields we set.
    properties: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # The admin password is not kept: it is set in the container at create. The Valkey keys are
    # kept encrypted, because listKeys must return them.
    secret: Mapped[bytes | None] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class AzureSqlDatabase(Base):
    """A database of a Postgres server (or the one `default` database of a Managed Redis
    cluster)."""

    __tablename__ = "azure_sql_databases"
    __table_args__ = (UniqueConstraint("instance_id", "name"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    instance_id: Mapped[UUID] = mapped_column(
        ForeignKey("azure_sql_instances.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str]
    properties: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))


class AzureSqlBackup(Base):
    """An on-demand backup: a `pg_dump` file in the server's own volume."""

    __tablename__ = "azure_sql_backups"
    __table_args__ = (UniqueConstraint("instance_id", "name"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    instance_id: Mapped[UUID] = mapped_column(
        ForeignKey("azure_sql_instances.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str]
    # The file name inside the backup folder of the volume.
    file: Mapped[str]
    taken_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class AzureSqlParameter(Base):
    """A Postgres parameter set by Azure's configuration calls, applied at the next start."""

    __tablename__ = "azure_sql_parameters"
    __table_args__ = (UniqueConstraint("instance_id", "name"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    instance_id: Mapped[UUID] = mapped_column(
        ForeignKey("azure_sql_instances.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str]
    value: Mapped[str]
