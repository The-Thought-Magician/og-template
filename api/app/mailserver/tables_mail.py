"""Tables of our own mail server. They sit on `Base` of app.models, with the `mailsrv_` prefix.

The name `mail_messages` belongs to the forwarding of app/mail.py, so nothing here uses it.
Raw messages are kept in the database as bytes. Every row that a counter or a queue reads is
changed in a transaction that locks its owner row first.
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    ForeignKey,
    Index,
    LargeBinary,
    String,
    UniqueConstraint,
    func,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class MailDomain(Base):
    """A domain we receive mail for and may send as. Names are lower case ASCII (punycode)."""

    __tablename__ = "mailsrv_domains"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(unique=True)
    enabled: Mapped[bool] = mapped_column(default=True, server_default=true())
    dkim_selector: Mapped[str] = mapped_column(default="mail", server_default="mail")
    # The PEM key, encrypted with MAILSERVER_KEY_SECRET. Empty until a key is made.
    dkim_private: Mapped[bytes | None] = mapped_column(LargeBinary)
    # The p= value for the DNS record, base64 of the public key in DER form.
    dkim_public: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class MailAccount(Base):
    """A mailbox. Its address is local_part@domain. Counters are changed under a row lock."""

    __tablename__ = "mailsrv_accounts"
    __table_args__ = (UniqueConstraint("domain_id", "local_part"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    domain_id: Mapped[UUID] = mapped_column(
        ForeignKey("mailsrv_domains.id", ondelete="CASCADE"), index=True
    )
    local_part: Mapped[str]
    password_hash: Mapped[str | None]
    enabled: Mapped[bool] = mapped_column(default=True, server_default=true())
    quota_bytes: Mapped[int] = mapped_column(BigInteger)
    used_bytes: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    # The next UID to give out in any folder, and the last modification sequence in the account.
    next_uid: Mapped[int] = mapped_column(BigInteger, default=1, server_default="1")
    modseq: Mapped[int] = mapped_column(BigInteger, default=1, server_default="1")
    failed_logins: Mapped[int] = mapped_column(default=0, server_default="0")
    locked_until: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class MailAlias(Base):
    """An address that passes mail to another address. The target is local or outside."""

    __tablename__ = "mailsrv_aliases"
    __table_args__ = (UniqueConstraint("domain_id", "local_part"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    domain_id: Mapped[UUID] = mapped_column(
        ForeignKey("mailsrv_domains.id", ondelete="CASCADE"), index=True
    )
    local_part: Mapped[str]
    target: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class MailAppPassword(Base):
    """A password for one client. Only its hash is stored, and revoking it keeps the row."""

    __tablename__ = "mailsrv_app_passwords"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("mailsrv_accounts.id", ondelete="CASCADE"), index=True
    )
    label: Mapped[str]
    password_hash: Mapped[str]
    last_used_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class MailFolder(Base):
    """A mailbox folder. UIDVALIDITY changes only if the folder is made again."""

    __tablename__ = "mailsrv_folders"
    __table_args__ = (UniqueConstraint("account_id", "name"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("mailsrv_accounts.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str]
    # One of the SPECIAL-USE names, such as \Sent or \Junk, or empty.
    special_use: Mapped[str | None]
    uidvalidity: Mapped[int] = mapped_column(BigInteger)
    subscribed: Mapped[bool] = mapped_column(default=True, server_default=true())


class MailItem(Base):
    """One stored message in one folder. Flags are IMAP flags such as \\Seen, as text."""

    __tablename__ = "mailsrv_items"
    __table_args__ = (
        UniqueConstraint("folder_id", "uid"),
        Index("ix_mailsrv_items_folder_modseq", "folder_id", "modseq"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    account_id: Mapped[UUID] = mapped_column(
        ForeignKey("mailsrv_accounts.id", ondelete="CASCADE"), index=True
    )
    folder_id: Mapped[UUID] = mapped_column(ForeignKey("mailsrv_folders.id", ondelete="CASCADE"))
    uid: Mapped[int] = mapped_column(BigInteger)
    modseq: Mapped[int] = mapped_column(BigInteger)
    flags: Mapped[list[str]] = mapped_column(ARRAY(String), default=lambda: [], server_default="{}")
    internal_date: Mapped[datetime]
    size: Mapped[int] = mapped_column(BigInteger)
    raw: Mapped[bytes] = mapped_column(LargeBinary)


class MailOutbound(Base):
    """One message to one recipient, waiting to be sent. One row per recipient."""

    __tablename__ = "mailsrv_outbound"
    __table_args__ = (Index("ix_mailsrv_outbound_due", "next_attempt_at"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    # Empty for bounces that go to no account. Otherwise the account that sent it.
    account_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("mailsrv_accounts.id", ondelete="SET NULL"), index=True
    )
    # The envelope sender. Empty is the null sender of a bounce, which never bounces.
    sender: Mapped[str]
    recipient: Mapped[str]
    recipient_domain: Mapped[str] = mapped_column(index=True)
    raw: Mapped[bytes] = mapped_column(LargeBinary)
    # DSN parameters from the client: RET, ENVID, NOTIFY and ORCPT. Empty when not sent.
    dsn_ret: Mapped[str | None]
    dsn_envid: Mapped[str | None]
    dsn_notify: Mapped[str | None]
    dsn_orcpt: Mapped[str | None]
    # queued, sent, failed. A row stays until its result is kept.
    status: Mapped[str] = mapped_column(default="queued", server_default="queued")
    attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(server_default=func.now())
    # A worker holds the row until this time. After it passes, another worker may take it.
    leased_until: Mapped[datetime | None]
    last_error: Mapped[str | None]
    used_tls: Mapped[bool] = mapped_column(default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    finished_at: Mapped[datetime | None]


class MailGreylist(Base):
    """One greylisting triplet: network, sender and recipient, as a hash key."""

    __tablename__ = "mailsrv_greylist"

    key: Mapped[str] = mapped_column(primary_key=True)
    first_seen: Mapped[datetime]
    passed_at: Mapped[datetime | None]


class MailBlock(Base):
    """A block of an address, a domain or an IP. The value is lower case."""

    __tablename__ = "mailsrv_blocks"
    __table_args__ = (UniqueConstraint("kind", "value"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    kind: Mapped[str]
    value: Mapped[str]
    reason: Mapped[str] = mapped_column(default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class MailRateWindow(Base):
    """A counter for one key and one time window, such as sends of one account in one hour."""

    __tablename__ = "mailsrv_rate"

    key: Mapped[str] = mapped_column(primary_key=True)
    count: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    expires_at: Mapped[datetime]
