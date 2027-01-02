"""Tables of the Entra sign-in of people: the sign-in state of a user, the redirect addresses of
each application, the
consent a user gave, one-time authorization codes, device codes, refresh tokens and mail codes.

Secrets are never kept as text: a password is a hash, an authenticator secret is encrypted with the
server's key, and codes and refresh tokens are kept as their SHA-256 digests.
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    ForeignKey,
    Integer,
    LargeBinary,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.cloud.identity.tables_azure import EntraUser  # noqa: F401 (registers entra_users for the FKs)
from app.models import Base


class EntraSignInState(Base):
    """The sign-in side of a person: the authenticator secret, the lock count and the last sign-in.

    One row per person in `entra_users`, made on the first sign-in. The secrets are encrypted with
    the server key. `totp_pending` holds a secret that the first right code has not confirmed yet.
    """

    __tablename__ = "entra_signin_states"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("entra_users.id", ondelete="CASCADE"), primary_key=True
    )
    totp_secret: Mapped[bytes | None] = mapped_column(LargeBinary)
    totp_pending: Mapped[bytes | None] = mapped_column(LargeBinary)
    totp_last_step: Mapped[int] = mapped_column(BigInteger, server_default=text("-1"))
    failures: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    window_start: Mapped[datetime | None]
    locked_until: Mapped[datetime | None]
    last_sign_in_at: Mapped[datetime | None]


class EntraPasswordAttempt(Base):
    """The wrong passwords of one email, known or not, so a lock does not show which emails exist.

    Keyed by the email as typed (lower case, trimmed). A row is removed by `expire` once its window
    is over, so a flood of unknown emails cannot grow the table without limit.
    """

    __tablename__ = "entra_password_attempts"

    upn: Mapped[str] = mapped_column(Text, primary_key=True)
    failures: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    window_start: Mapped[datetime | None]
    locked_until: Mapped[datetime | None]


class EntraAppRedirect(Base):
    """A redirect address an application registered, under `web`, `spa` or `publicClient`.

    A sign-in must name one of them exactly; the kind is kept so that a read gives the same shape
    back.
    """

    __tablename__ = "entra_app_redirects"

    app_object_id: Mapped[str] = mapped_column(
        ForeignKey("entra_apps.id", ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(Text, primary_key=True)
    uri: Mapped[str] = mapped_column(Text, primary_key=True)


class EntraConsent(Base):
    """The scopes a user allowed one application. `scope` is the space-separated list."""

    __tablename__ = "entra_consents"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("entra_users.id", ondelete="CASCADE"), primary_key=True
    )
    client_id: Mapped[str] = mapped_column(Text, primary_key=True)
    scope: Mapped[str] = mapped_column(Text)
    granted_at: Mapped[datetime]


class EntraAuthCode(Base):
    """A one-time authorization code, kept as its digest. It lasts about a minute."""

    __tablename__ = "entra_auth_codes"

    code_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("entra_users.id", ondelete="CASCADE"), index=True
    )
    client_id: Mapped[str] = mapped_column(Text)
    redirect_uri: Mapped[str] = mapped_column(Text)
    scope: Mapped[str] = mapped_column(Text)
    code_challenge: Mapped[str] = mapped_column(Text)
    nonce: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime]
    used: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class EntraDeviceCode(Base):
    """A device sign-in waiting for a user. The device code is kept as its digest; the user code is
    typed on the sign-in page and is not secret."""

    __tablename__ = "entra_device_codes"
    __table_args__ = (UniqueConstraint("user_code", name="entra_device_codes_user_code_key"),)

    device_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    user_code: Mapped[str] = mapped_column(Text)
    client_id: Mapped[str] = mapped_column(Text)
    scope: Mapped[str] = mapped_column(Text)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("entra_users.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime]
    interval: Mapped[int] = mapped_column(Integer, server_default=text("5"))
    last_poll_at: Mapped[datetime | None]
    # Set when the person declines on the sign-in page; the next poll then gets
    # authorization_declined.
    declined: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class EntraRefresh(Base):
    """A refresh token, kept as its digest. Each use is replaced by a new one."""

    __tablename__ = "entra_refresh_tokens"

    token_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("entra_users.id", ondelete="CASCADE"), index=True
    )
    client_id: Mapped[str] = mapped_column(Text)
    scope: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime]
    expires_at: Mapped[datetime]


class EntraSignInCode(Base):
    """The one mail code a user may have at a time, kept as its digest."""

    __tablename__ = "entra_signin_codes"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("entra_users.id", ondelete="CASCADE"), primary_key=True
    )
    code_hash: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime]
    # When the code was mailed; a new one is not mailed within a minute of it.
    sent_at: Mapped[datetime]
