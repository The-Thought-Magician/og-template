"""Tables of the IMAP and ManageSieve halves. They sit on `Base` of app.models, with `mailsrv_`.

A removed message leaves a row in `mailsrv_expunged`, so that a QRESYNC client can be told which
UIDs went away while it was offline. Sieve scripts are kept per account, and one may be active.
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class MailExpunged(Base):
    """One UID that was removed from a folder, with the modification sequence of the removal."""

    __tablename__ = "mailsrv_expunged"
    __table_args__ = (Index("ix_mailsrv_expunged_folder_modseq", "folder_id", "modseq"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("mailsrv_accounts.id", ondelete="CASCADE"), index=True
    )
    folder_id: Mapped[UUID] = mapped_column(ForeignKey("mailsrv_folders.id", ondelete="CASCADE"))
    uid: Mapped[int] = mapped_column(BigInteger)
    modseq: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class MailSieveScript(Base):
    """A Sieve filter script of one account. At most one script per account is active."""

    __tablename__ = "mailsrv_sieve_scripts"
    __table_args__ = (
        UniqueConstraint("account_id", "name"),
        # The database refuses a second active script, even when two writers race.
        Index(
            "ix_mailsrv_sieve_scripts_one_active",
            "account_id",
            unique=True,
            postgresql_where=text("active"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("mailsrv_accounts.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(128))
    body: Mapped[str] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(default=False, server_default=false())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())
