"""Tables of our own error tracking. They use Base of app.models."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, ForeignKey, Identity, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class ErrorProject(Base):
    """One place errors are sent to. Its public key is in the DSN, and it can be revoked."""

    __tablename__ = "error_projects"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    # The short number in the DSN, which SDKs need to be a whole number.
    number: Mapped[int] = mapped_column(BigInteger, Identity(), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    public_key: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]


class ErrorRelease(Base):
    """A release version seen in a project, kept so that the screens can list them."""

    __tablename__ = "error_releases"

    project_id: Mapped[UUID] = mapped_column(
        ForeignKey("error_projects.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[str] = mapped_column(String(120), primary_key=True)
    first_seen: Mapped[datetime]


class ErrorGroup(Base):
    """Events that look alike. `count` is every event ever seen, even after old ones are removed."""

    __tablename__ = "error_groups"
    __table_args__ = (
        UniqueConstraint("project_id", "fingerprint", name="uq_error_groups_fingerprint"),
        Index("ix_error_groups_project_seen", "project_id", "status", "last_seen"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("error_projects.id", ondelete="CASCADE"))
    fingerprint: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(300))
    kind: Mapped[str] = mapped_column(String(200))
    culprit: Mapped[str] = mapped_column(String(300), default="", server_default="")
    level: Mapped[str] = mapped_column(String(16))
    # open, resolved or ignored. A new event reopens a resolved group.
    status: Mapped[str] = mapped_column(String(16), default="open", server_default="open")
    first_seen: Mapped[datetime]
    last_seen: Mapped[datetime]
    count: Mapped[int] = mapped_column(BigInteger, default=1, server_default="1")
    last_release: Mapped[str | None] = mapped_column(String(120))


class ErrorEvent(Base):
    """One error as it came in. `data` holds the cleaned exception, frames and tags."""

    __tablename__ = "error_events"
    __table_args__ = (
        UniqueConstraint("project_id", "event_id", name="uq_error_events_event"),
        Index("ix_error_events_group_received", "group_id", "received_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    project_id: Mapped[UUID] = mapped_column(ForeignKey("error_projects.id", ondelete="CASCADE"))
    group_id: Mapped[UUID] = mapped_column(ForeignKey("error_groups.id", ondelete="CASCADE"))
    # The 32 hex digits the SDK chose, so that a resend of the same event is stored once.
    event_id: Mapped[str] = mapped_column(String(32))
    occurred_at: Mapped[datetime]
    received_at: Mapped[datetime]
    level: Mapped[str] = mapped_column(String(16))
    release: Mapped[str | None] = mapped_column(String(120))
    environment: Mapped[str | None] = mapped_column(String(64))
    message: Mapped[str] = mapped_column(String(2000), default="", server_default="")
    data: Mapped[dict] = mapped_column(JSONB, default=dict)
    size: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
