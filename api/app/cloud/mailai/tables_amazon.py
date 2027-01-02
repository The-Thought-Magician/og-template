"""Tables of the Amazon mail and AI calls, on the app's Base. No row keeps what was written:
a sent email keeps its id and its time, and a model call keeps a count."""

from datetime import date, datetime

from sqlalchemy import BigInteger, ForeignKey, Identity, Index, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class CloudMailSent(Base):
    """One email the server sent for a key. It counts toward the key's 24-hour quota."""

    __tablename__ = "cloud_mail_sent"
    __table_args__ = (Index("ix_cloud_mail_sent_key_time", "key_id", "sent_at"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    key_id: Mapped[str] = mapped_column(ForeignKey("cloud_keys.id", ondelete="CASCADE"))
    sent_at: Mapped[datetime]
    message_id: Mapped[str]


class CloudAiUse(Base):
    """The AI requests one key made on one UTC day."""

    __tablename__ = "cloud_ai_uses"

    key_id: Mapped[str] = mapped_column(
        ForeignKey("cloud_keys.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(primary_key=True)
    used: Mapped[int] = mapped_column(default=0, server_default=text("0"))
