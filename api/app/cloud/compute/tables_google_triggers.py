"""The table of Cloud Build triggers: one row per trigger, with its body as the client sent it
(checked).

A trigger's `id` is a UUID made here, as Cloud Build's is. Its `name` is the client's own name, and
the key that
made it owns it.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, Identity, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class GoogleBuildTrigger(Base):
    """A Cloud Build trigger of one project and location. `body` is the trigger's fields that were
    kept."""

    __tablename__ = "cloud_google_triggers"
    __table_args__ = (UniqueConstraint("project", "location", "trigger_id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    project: Mapped[str]
    location: Mapped[str]
    trigger_id: Mapped[str]
    name: Mapped[str] = mapped_column(server_default=text("''"))
    owner_prefix: Mapped[str] = mapped_column(server_default=text("''"))
    disabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    body: Mapped[dict[str, Any]] = mapped_column(JSONB)
    create_time: Mapped[datetime]
    update_time: Mapped[datetime]
