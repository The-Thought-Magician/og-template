"""The store's table: one row per install.

A removed app keeps its row, so that a reinstall can reuse the data and the sealed secrets that
were kept. Erasing the data clears the sealed secrets as well.
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, Index, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base

STATUSES = ("installing", "running", "stopped", "updating", "removing", "failed", "removed")
LIVE = tuple(status for status in STATUSES if status != "removed")
STATUS_LIST = ", ".join(f"'{status}'" for status in STATUSES)


class StoreApp(Base):
    __tablename__ = "store_apps"
    __table_args__ = (
        # Only one live install of each app; removed rows may stay beside it.
        Index(
            "store_apps_one_live", "slug", unique=True, postgresql_where=text("status <> 'removed'")
        ),
        CheckConstraint(f"status IN ({STATUS_LIST})", name="store_apps_status"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    slug: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(16))
    # Container names, volume names and the images last run, in the recipe's order.
    services: Mapped[list[str]] = mapped_column(JSONB)
    volumes: Mapped[list[str]] = mapped_column(JSONB)
    images: Mapped[list[str]] = mapped_column(JSONB)
    # Service name -> port on 127.0.0.1. Nothing else is published.
    ports: Mapped[dict[str, int]] = mapped_column(JSONB)
    memory_mb: Mapped[int]
    # The secrets made at install, sealed with STORE_KEY. Never shown through the API.
    sealed_secrets: Mapped[str | None] = mapped_column(Text)
    # A plain sentence for the owner. Never a stack trace or a secret.
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())
