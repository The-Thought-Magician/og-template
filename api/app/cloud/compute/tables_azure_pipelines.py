"""Tables of Azure Pipelines: build definitions, builds, and the logs of their steps.

A definition and a build are kept by organization and project, as Azure keeps them. A build keeps
the
definition as it was when it was queued, so a later change to the definition does not change it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, ForeignKey, Identity, Integer, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class AzurePipelineDefinition(Base):
    """A build definition. `body` is the definition as the client sent it, checked and stored."""

    __tablename__ = "cloud_azure_definitions"
    __table_args__ = (UniqueConstraint("organization", "project", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    organization: Mapped[str]
    project: Mapped[str]
    name: Mapped[str]
    revision: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    body: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    build_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AzurePipelineBuild(Base):
    """One build. `body` is the request and the definition's snapshot; `timeline` holds one record
    per step."""

    __tablename__ = "cloud_azure_builds"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    organization: Mapped[str]
    project: Mapped[str]
    definition_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cloud_azure_definitions.id", ondelete="CASCADE"), index=True
    )
    number: Mapped[str]
    # notStarted, inProgress, cancelling, completed: the names Azure uses.
    status: Mapped[str] = mapped_column(server_default=text("'notStarted'"))
    result: Mapped[str | None]
    body: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    timeline: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb")
    )
    cancel_requested: Mapped[bool] = mapped_column(server_default=text("false"))
    key_id: Mapped[str] = mapped_column(server_default=text("''"))
    queued_at: Mapped[datetime] = mapped_column(server_default=func.now())
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class AzurePipelineLog(Base):
    """The log of one step. `log_id` is the number Azure shows for it, counted from 1 in each
    build."""

    __tablename__ = "cloud_azure_build_logs"
    __table_args__ = (UniqueConstraint("build_id", "log_id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    build_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cloud_azure_builds.id", ondelete="CASCADE"), index=True
    )
    log_id: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text, server_default=text("''"))
    line_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
