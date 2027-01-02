"""Tables of Azure virtual machines. A machine is one container with the limits of its size, see
docs/cloud/compute-azure-vms.md.

The name rules are the same as for the container tables: a lower-case copy of each name is unique
and used
for lookups. `desired` is the state the caller asked for (Running, Stopped or Deallocated). The live
state is
read from the container driver on each read, and it is never stored.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, Identity, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class CloudVirtualMachine(Base):
    """A virtual machine. `body` keeps the resource as sent, without secrets, and `size` is its VM
    size name."""

    __tablename__ = "cloud_virtual_machines"
    __table_args__ = (UniqueConstraint("subscription_id", "resource_group_key", "name_key"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    subscription_id: Mapped[str] = mapped_column(String(36))
    resource_group: Mapped[str] = mapped_column(String(90))
    resource_group_key: Mapped[str] = mapped_column(String(90))
    name: Mapped[str] = mapped_column(String(64))
    name_key: Mapped[str] = mapped_column(String(64))
    location: Mapped[str] = mapped_column(String(64))
    size: Mapped[str] = mapped_column(String(64))
    tags: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    body: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    host_ports: Mapped[dict[str, int]] = mapped_column(JSONB, default=dict)
    driver_name: Mapped[str] = mapped_column(String(80), default="")
    desired: Mapped[str] = mapped_column(String(16), default="Running")
    generation: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
