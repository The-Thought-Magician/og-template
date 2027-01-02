"""The tables of Cloud Functions 1st gen (the v1 API).

A function keeps its body as the client sent it (checked), in one row per name. A run is one go of
the
function's box: its deploy, a call, a Pub/Sub event or a webhook request. Its input and its output
are kept
in the row, and the runner writes the status when the box ends.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Identity, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class GoogleGen1Function(Base):
    """A 1st gen function. `state` is DEPLOYING until its deploy run ends, which `run_id` names."""

    __tablename__ = "cloud_google_gen1_functions"
    __table_args__ = (UniqueConstraint("project", "location", "function_id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    project: Mapped[str]
    location: Mapped[str]
    function_id: Mapped[str]
    owner_prefix: Mapped[str] = mapped_column(server_default=text("''"))
    state: Mapped[str] = mapped_column(server_default=text("'DEPLOYING'"))
    body: Mapped[dict[str, Any]] = mapped_column(JSONB)
    run_id: Mapped[str] = mapped_column(server_default=text("''"))
    create_time: Mapped[datetime]
    update_time: Mapped[datetime]


class GoogleGen1Run(Base):
    """One run of a 1st gen function. `kind` is deploy, call, event or webhook; `status` is QUEUED
    until the runner ends it."""

    __tablename__ = "cloud_google_gen1_runs"
    __table_args__ = (UniqueConstraint("run_id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    run_id: Mapped[str]
    project: Mapped[str]
    location: Mapped[str]
    function_id: Mapped[str]
    kind: Mapped[str]
    status: Mapped[str]
    # The input the box gets, as text: the call's data, an event as JSON, or a webhook request as
    # JSON.
    data: Mapped[str] = mapped_column(Text, server_default=text("''"))
    # The box's output, cut to its limit.
    result: Mapped[str] = mapped_column(Text, server_default=text("''"))
    # The sentence a run that did not succeed ends with.
    message: Mapped[str] = mapped_column(server_default=text("''"))
    create_time: Mapped[datetime]
    finish_time: Mapped[datetime | None]
