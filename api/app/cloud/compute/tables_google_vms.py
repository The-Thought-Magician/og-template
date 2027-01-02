"""Tables of Compute Engine virtual machines: one row per instance, and one row per operation.

A machine is one container with the CPU and memory of its machine type. The container's docker name
is kept on
the row, so a stop, a start or a delete finds the box it made. Operations are kept so that
`operations.get`
can answer for a call made earlier.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Identity, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class CloudGceInstance(Base):
    """An instance. `body` holds the fields the cloud accepted, as stored; `status` is the last
    state we set."""

    __tablename__ = "cloud_gce_instances"
    __table_args__ = (
        UniqueConstraint("project", "zone", "name", name="uq_cloud_gce_instances_name"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    project: Mapped[str]
    zone: Mapped[str]
    name: Mapped[str]
    machine_type: Mapped[str]
    status: Mapped[str] = mapped_column(server_default=text("'PROVISIONING'"))
    body: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # The docker name of the box, NULL until the box is made. Short and fixed, never the cloud's own
    # name.
    driver_name: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudGceOperation(Base):
    """A zone operation. Every call here finishes at once, so each row is DONE when it is
    written."""

    __tablename__ = "cloud_gce_operations"

    name: Mapped[str] = mapped_column(primary_key=True)
    project: Mapped[str]
    zone: Mapped[str]
    operation_type: Mapped[str]
    target_link: Mapped[str] = mapped_column(server_default=text("''"))
    target_name: Mapped[str] = mapped_column(server_default=text("''"))
    status: Mapped[str] = mapped_column(server_default=text("'DONE'"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
