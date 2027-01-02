"""Tables of Oracle's container instances: one row per instance (with its one container), and one
row
per work request. Each row is one cloud object, and its names and ids are the cloud's own.

An instance holds exactly one container here, so the container's id is kept on the instance row.
The docker id of the container is kept too, so a stop or a delete finds the box it made.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class CloudOciContainerInstance(Base):
    """A container instance. `config` holds the shape config, graceful timeout, restart policy and
    security context; `container` holds the container's own details, as the cloud accepted them."""

    __tablename__ = "cloud_oci_container_instances"

    id: Mapped[str] = mapped_column(primary_key=True)
    container_id: Mapped[str] = mapped_column(unique=True)
    # The tenancy of the key that made it: what a name is unique in.
    scope: Mapped[str] = mapped_column(server_default=text("''"))
    display_name: Mapped[str]
    compartment_id: Mapped[str]
    availability_domain: Mapped[str] = mapped_column(server_default=text("''"))
    shape: Mapped[str]
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    container: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # Our volumes of this instance: the cloud's name, the short name the driver knows, and the type.
    volumes: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    freeform_tags: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    defined_tags: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    lifecycle_state: Mapped[str]
    lifecycle_details: Mapped[str] = mapped_column(server_default=text("''"))
    # The docker id of the container, NULL until it is made.
    driver_ref: Mapped[str | None]
    # The work request of the create, so a replay of the create finds it.
    create_work: Mapped[str] = mapped_column(server_default=text("''"))
    # The retry token of the create, kept for a day, as the cloud does.
    retry_token: Mapped[str | None]
    retry_at: Mapped[datetime | None]
    time_terminated: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudOciWorkRequest(Base):
    """A work request of a container instance call. Each change leaves one, already finished when
    the call answers, so the id in the answer's header can be read back."""

    __tablename__ = "cloud_oci_work_requests"

    id: Mapped[str] = mapped_column(primary_key=True)
    scope: Mapped[str] = mapped_column(server_default=text("''"))
    # The display name of the instance the work is about, so a key sees only its own prefix.
    name: Mapped[str] = mapped_column(server_default=text("''"))
    operation: Mapped[str]
    compartment_id: Mapped[str]
    status: Mapped[str]
    percent_complete: Mapped[float] = mapped_column(server_default=text("0"))
    # The entities the work touched, as the cloud lists them.
    resources: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb")
    )
    logs: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    errors: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    time_accepted: Mapped[datetime]
    time_started: Mapped[datetime | None]
    time_finished: Mapped[datetime | None]
