"""Tables of Amazon's container and virtual machine calls, on app.models.Base.

A row is one of our clusters, task definitions, tasks, services or virtual machines. The real
container is found by its Docker id, and the driver never touches anything that is not ours.
Each table has a key_id: the key that made the row, so that one key cannot use another key's rows.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Identity, Integer, String, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class EcsCluster(Base):
    """A cluster. Deleted clusters stay as INACTIVE rows, so a name can be made again."""

    __tablename__ = "compute_ecs_clusters"
    __table_args__ = (UniqueConstraint("name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str]
    key_id: Mapped[str]
    status: Mapped[str] = mapped_column(server_default=text("'ACTIVE'"))
    tags: Mapped[list[dict[str, str]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class EcsTaskDefinition(Base):
    """One revision of a family. `body` is the checked definition, as it is sent back."""

    __tablename__ = "compute_ecs_task_defs"
    __table_args__ = (UniqueConstraint("family", "revision"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    family: Mapped[str]
    revision: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(server_default=text("'ACTIVE'"))
    body: Mapped[dict[str, Any]] = mapped_column(JSONB)
    tags: Mapped[list[dict[str, str]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    key_id: Mapped[str]
    registered_at: Mapped[datetime] = mapped_column(server_default=func.now())
    deregistered_at: Mapped[datetime | None]


class EcsTask(Base):
    """One task: one container of our own, with its limits, ports and state."""

    __tablename__ = "compute_ecs_tasks"
    __table_args__ = (UniqueConstraint("cluster_name", "client_token"),)

    # The task's id, 32 lower-case hex characters. It is also the container's short name.
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    cluster_name: Mapped[str]
    task_def_arn: Mapped[str]
    # The container's name in its definition, which is what Amazon shows for it.
    container_name: Mapped[str]
    # The Docker id of the container. The driver finds it by this, and it carries our label.
    container_id: Mapped[str]
    image: Mapped[str]
    cpu_units: Mapped[int] = mapped_column(Integer)
    memory_mb: Mapped[int] = mapped_column(Integer)
    # Each entry: {"containerPort": n, "hostPort": n} with the host port on 127.0.0.1.
    ports: Mapped[list[dict[str, int]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    overrides: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    started_by: Mapped[str] = mapped_column(server_default=text("''"))
    group_name: Mapped[str] = mapped_column(server_default=text("''"))
    key_id: Mapped[str]
    client_token: Mapped[str | None]
    tags: Mapped[list[dict[str, str]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    desired: Mapped[str] = mapped_column(server_default=text("'RUNNING'"))
    last: Mapped[str] = mapped_column(server_default=text("'RUNNING'"))
    stop_code: Mapped[str | None]
    stop_reason: Mapped[str | None]
    # The container's exit code once it ends, and the last lines of its log. The container is
    # removed, so they are kept here.
    exit_code: Mapped[int | None]
    log_tail: Mapped[str] = mapped_column(Text, server_default=text("''"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    started_at: Mapped[datetime | None]
    stopped_at: Mapped[datetime | None]


class EcsService(Base):
    """A service keeps its count of tasks. Deleted services stay as INACTIVE rows."""

    __tablename__ = "compute_ecs_services"
    __table_args__ = (UniqueConstraint("cluster_name", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    cluster_name: Mapped[str]
    name: Mapped[str]
    status: Mapped[str] = mapped_column(server_default=text("'ACTIVE'"))
    desired: Mapped[int] = mapped_column(Integer)
    task_def_arn: Mapped[str]
    tags: Mapped[list[dict[str, str]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    key_id: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Ec2Instance(Base):
    """A virtual machine: one container of our own, with the limits of its size."""

    __tablename__ = "compute_ec2_instances"
    __table_args__ = (UniqueConstraint("key_id", "client_token"),)

    # "i-" and 17 lower-case hex characters.
    id: Mapped[str] = mapped_column(String(19), primary_key=True)
    reservation_id: Mapped[str]
    key_id: Mapped[str]
    image_id: Mapped[str]
    instance_type: Mapped[str]
    container_id: Mapped[str]
    state: Mapped[str] = mapped_column(server_default=text("'pending'"))
    state_reason: Mapped[str | None]
    client_token: Mapped[str | None]
    tags: Mapped[list[dict[str, str]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    launched_at: Mapped[datetime] = mapped_column(server_default=func.now())
    stopped_at: Mapped[datetime | None]
