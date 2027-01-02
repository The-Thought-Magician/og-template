"""Tables of Azure Container Registry tasks and runs: one row per task, one per run, and one log per
run.

A task and a run belong to one registry, and a delete of the registry removes them (the foreign keys
cascade).
The steps and the values of a run are kept as the client sent them, so a run can be read back as it
was asked.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, ForeignKey, Identity, Integer, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class CloudAcrTask(Base):
    __tablename__ = "cloud_acr_tasks"
    __table_args__ = (UniqueConstraint("registry_id", "name_key", name="uq_cloud_acr_tasks_name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    registry_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cloud_acr_registries.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str]
    # Task names are compared in lower case, as the registry names are.
    name_key: Mapped[str]
    location: Mapped[str]
    # The task as the cloud accepted it, without its read-only fields, which are made when it is
    # read.
    body: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(server_default="Enabled")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudAcrRun(Base):
    __tablename__ = "cloud_acr_runs"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    registry_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cloud_acr_registries.id", ondelete="CASCADE"), index=True
    )
    # The run id the cloud shows, made from the row id when the run is queued. Unique on the whole
    # machine.
    run_id: Mapped[str] = mapped_column(unique=True)
    run_type: Mapped[str]
    status: Mapped[str] = mapped_column(index=True)
    task_name: Mapped[str | None]
    # The steps, the platform, the timeout and the values the run was asked with.
    body: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    is_archive_enabled: Mapped[bool] = mapped_column(server_default=text("false"))
    cancel_requested: Mapped[bool] = mapped_column(server_default=text("false"))
    error_message: Mapped[str] = mapped_column(server_default="")
    timeout_s: Mapped[int] = mapped_column(Integer, server_default=text("3600"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class CloudAcrRunLog(Base):
    __tablename__ = "cloud_acr_run_logs"

    run_pk: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cloud_acr_runs.id", ondelete="CASCADE"), primary_key=True
    )
    content: Mapped[str] = mapped_column(server_default="")
    line_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
