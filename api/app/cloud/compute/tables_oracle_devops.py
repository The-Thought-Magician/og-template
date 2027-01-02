"""Tables of OCI DevOps: DevOps projects, build pipelines and their build stages.

The IDs are OCIDs, made here. A build run is not kept: a run needs the code from a repository, which
this
machine does not have, so it is refused when it is asked for (see
docs/cloud/compute-oracle-devops.md).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import ForeignKey, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class OciDevopsProject(Base):
    __tablename__ = "cloud_oci_devops_projects"
    __table_args__ = (UniqueConstraint("compartment_id", "name"),)

    ocid: Mapped[str] = mapped_column(primary_key=True)
    compartment_id: Mapped[str]
    name: Mapped[str]
    description: Mapped[str] = mapped_column(Text, server_default=text("''"))
    namespace: Mapped[str] = mapped_column(server_default=text("''"))
    tags: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    defined_tags: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class OciBuildPipeline(Base):
    __tablename__ = "cloud_oci_build_pipelines"

    ocid: Mapped[str] = mapped_column(primary_key=True)
    project_ocid: Mapped[str] = mapped_column(
        ForeignKey("cloud_oci_devops_projects.ocid", ondelete="CASCADE"), index=True
    )
    display_name: Mapped[str]
    description: Mapped[str] = mapped_column(Text, server_default=text("''"))
    parameters: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb")
    )
    tags: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    defined_tags: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class OciBuildStage(Base):
    """A build stage, as the client sent it. Only BUILD stages are kept; the stage itself is never
    run here."""

    __tablename__ = "cloud_oci_build_stages"

    ocid: Mapped[str] = mapped_column(primary_key=True)
    pipeline_ocid: Mapped[str] = mapped_column(
        ForeignKey("cloud_oci_build_pipelines.ocid", ondelete="CASCADE"), index=True
    )
    display_name: Mapped[str]
    description: Mapped[str] = mapped_column(Text, server_default=text("''"))
    stage_type: Mapped[str] = mapped_column(server_default=text("'BUILD'"))
    body: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    tags: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    defined_tags: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())
