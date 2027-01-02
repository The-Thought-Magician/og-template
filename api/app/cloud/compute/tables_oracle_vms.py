"""Tables of OCI Compute instances: one row per instance. Each row is one cloud object, and its ids
and names are the
cloud's own. The docker name of its box is kept on the row, so a start, a stop or a terminate finds
the box it made.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class CloudOciInstance(Base):
    """An instance. `config` holds the shape config, the image, the launch details the cloud
    accepted, and the
    subnet reference; `lifecycle_state` is the last state set, and the live box is read when it is
    asked for."""

    __tablename__ = "cloud_oci_compute_instances"

    id: Mapped[str] = mapped_column(primary_key=True)
    # The tenancy of the key that made it: what a name is unique in.
    scope: Mapped[str] = mapped_column(server_default=text("''"))
    display_name: Mapped[str]
    compartment_id: Mapped[str]
    availability_domain: Mapped[str] = mapped_column(server_default=text("''"))
    shape: Mapped[str]
    image_id: Mapped[str]
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    freeform_tags: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    defined_tags: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, server_default=text("'{}'::jsonb")
    )
    lifecycle_state: Mapped[str]
    # The docker name of the box, NULL until it is made. Short and fixed, never the cloud's own id.
    driver_name: Mapped[str | None]
    time_created: Mapped[datetime] = mapped_column(server_default=func.now())
