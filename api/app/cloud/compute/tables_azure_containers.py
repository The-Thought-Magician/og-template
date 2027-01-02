"""Tables of Azure Container Apps (environments and apps) and Container Instances (container
groups).

Azure's names are case-insensitive, so every name has a lower-case copy (`*_key`) that is unique and
used
for lookups. The name as sent is kept for the answers. `body` is the resource as the caller sent it,
with
read-only fields and secret values removed. `secrets_box` holds the secret values, encrypted with
the
server's secret. `host_ports` maps each container port to the host port on 127.0.0.1 that it got.

Only the wanted state (`desired`) is stored. The live state is read from the container driver on
each read.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, Identity, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class CloudContainerEnvironment(Base):
    """A managed environment of Container Apps. It has no network of its own here: it is a name and
    its settings."""

    __tablename__ = "cloud_container_environments"
    __table_args__ = (UniqueConstraint("subscription_id", "resource_group_key", "name_key"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    subscription_id: Mapped[str] = mapped_column(String(36))
    resource_group: Mapped[str] = mapped_column(String(90))
    resource_group_key: Mapped[str] = mapped_column(String(90))
    name: Mapped[str] = mapped_column(String(60))
    name_key: Mapped[str] = mapped_column(String(60))
    location: Mapped[str] = mapped_column(String(64))
    tags: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    body: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CloudContainerApp(Base):
    """A Container App. `generation` counts the PUTs that changed its template, and names its
    revision."""

    __tablename__ = "cloud_container_apps"
    __table_args__ = (UniqueConstraint("subscription_id", "resource_group_key", "name_key"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    subscription_id: Mapped[str] = mapped_column(String(36))
    resource_group: Mapped[str] = mapped_column(String(90))
    resource_group_key: Mapped[str] = mapped_column(String(90))
    name: Mapped[str] = mapped_column(String(60))
    name_key: Mapped[str] = mapped_column(String(60))
    environment_key: Mapped[str] = mapped_column(String(300))
    location: Mapped[str] = mapped_column(String(64))
    tags: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    body: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    secrets_box: Mapped[str] = mapped_column(Text, default="")
    host_ports: Mapped[dict[str, int]] = mapped_column(JSONB, default=dict)
    driver_name: Mapped[str] = mapped_column(String(80), default="")
    desired: Mapped[str] = mapped_column(String(16), default="Running")
    generation: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CloudContainerGroup(Base):
    """A container group of Container Instances: one container, with its own limits and ports."""

    __tablename__ = "cloud_container_groups"
    __table_args__ = (UniqueConstraint("subscription_id", "resource_group_key", "name_key"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    subscription_id: Mapped[str] = mapped_column(String(36))
    resource_group: Mapped[str] = mapped_column(String(90))
    resource_group_key: Mapped[str] = mapped_column(String(90))
    name: Mapped[str] = mapped_column(String(63))
    name_key: Mapped[str] = mapped_column(String(63))
    location: Mapped[str] = mapped_column(String(64))
    tags: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    body: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    secrets_box: Mapped[str] = mapped_column(Text, default="")
    host_ports: Mapped[dict[str, int]] = mapped_column(JSONB, default=dict)
    driver_name: Mapped[str] = mapped_column(String(80), default="")
    desired: Mapped[str] = mapped_column(String(16), default="Running")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
