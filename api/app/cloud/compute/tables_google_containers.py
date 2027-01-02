"""Tables of the Google Cloud Run calls, on Base of app.models.

A row keeps the resource as the client sent it, in JSON, so the answer has the fields the client
wrote. Output fields (times, etags, ports, the URL) are columns, so they are read and set apart.
Nothing here starts a container: the rows say what the driver was asked to run.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, Identity, Index, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class CloudRunResource(Base):
    """A service, a worker pool or a job of one project and location. `body` is as it was sent."""

    __tablename__ = "cloud_run_resources"
    __table_args__ = (UniqueConstraint("kind", "project", "location", "resource_id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    # service, worker_pool or job: the collection the name belongs to.
    kind: Mapped[str]
    project: Mapped[str]
    location: Mapped[str]
    resource_id: Mapped[str]
    uid: Mapped[str]
    body: Mapped[dict[str, Any]]
    generation: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    etag: Mapped[str]
    # The name prefix of the key that made it. Empty for a key with no prefix, which may use
    # nothing.
    owner_prefix: Mapped[str] = mapped_column(server_default=text("''"))
    # The revision that takes the traffic, by its ID. Empty for a job, which has no revisions.
    latest_revision: Mapped[str] = mapped_column(server_default=text("''"))
    create_time: Mapped[datetime]
    update_time: Mapped[datetime]


class CloudRunRevision(Base):
    """A revision of a service or worker pool: one container, and the host port it listens on."""

    __tablename__ = "cloud_run_revisions"
    __table_args__ = (
        UniqueConstraint("kind", "project", "location", "resource_id", "revision_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    kind: Mapped[str]
    project: Mapped[str]
    location: Mapped[str]
    # The service or worker pool this revision belongs to.
    resource_id: Mapped[str]
    revision_id: Mapped[str]
    uid: Mapped[str]
    # Counts up per service, so a new revision gets a new Docker name.
    number: Mapped[int] = mapped_column(BigInteger)
    body: Mapped[dict[str, Any]]
    # Empty folders this revision mounts, by their short names, kept in `extra` as {"volumes":
    # [...]}.
    extra: Mapped[dict[str, Any]]
    # True while its container runs. A revision that is replaced is stopped and keeps its row.
    running: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # The Docker ID of its container, empty when none runs.
    container: Mapped[str] = mapped_column(server_default=text("''"))
    # The host port on 127.0.0.1 that its container port is published on. Unique while it runs.
    host_port: Mapped[int | None]
    create_time: Mapped[datetime]


Index("cloud_run_revisions_host_port", CloudRunRevision.host_port, unique=True)


class CloudRunOperation(Base):
    """A finished operation of the Cloud Run calls, kept until the client deletes it."""

    __tablename__ = "cloud_run_operations"
    __table_args__ = (UniqueConstraint("project", "location", "op_id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    project: Mapped[str]
    location: Mapped[str]
    op_id: Mapped[str]
    # The resource the operation changed, by its full name. A key sees an operation only for its own
    # names.
    target: Mapped[str]
    owner_prefix: Mapped[str] = mapped_column(server_default=text("''"))
    body: Mapped[dict[str, Any]]
    create_time: Mapped[datetime]
