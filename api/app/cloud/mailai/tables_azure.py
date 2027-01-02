"""Tables of the Azure mail calls, on the app's Base. No row keeps the text of an email.

An operation keeps its id, its time, how many emails it sent, and the outcome. The 24-hour quota
counts `emails`.
"""

from datetime import datetime

from sqlalchemy import ForeignKey, Index
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class CloudMailOperation(Base):
    """One send of a key, as Azure's long-running operation. It is read back by its id."""

    __tablename__ = "cloud_mail_operations"
    __table_args__ = (Index("ix_cloud_mail_operations_key_time", "key_id", "created_at"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    key_id: Mapped[str] = mapped_column(ForeignKey("cloud_keys.id", ondelete="CASCADE"))
    created_at: Mapped[datetime]
    # How many emails the send made: one per address in `to`.
    emails: Mapped[int]
    # "Succeeded" or "Failed", as Azure's status names.
    status: Mapped[str]
    # Azure's error code for a failed send. Never the text of the error.
    error_code: Mapped[str | None]
