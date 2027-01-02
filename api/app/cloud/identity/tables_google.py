"""Tables of the Google Identity Platform calls. They are on the app's Base, so the migration of
the join step creates them. Each row belongs to one project, named as the cloud names it."""

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Index, LargeBinary, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class CloudIdentityProject(Base):
    """A project of Identity Platform on our server. `api_key` is the key the app's client sends
    as `?key=`; it is not a secret in the cloud either, and it names the project."""

    __tablename__ = "cloud_identity_projects"

    project: Mapped[str] = mapped_column(String(255), primary_key=True)
    api_key: Mapped[str] = mapped_column(String(64), unique=True)
    # The project's configuration as the admin calls set it: authorized domains, policy, sign-in.
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CloudIdentityUser(Base):
    """An account. `local_id` is the 28 character id the cloud gives; `email` is lower case.
    `valid_since` is a Unix time in seconds: refresh tokens made before it stop working."""

    __tablename__ = "cloud_identity_users"
    __table_args__ = (
        Index(
            "cloud_identity_users_email",
            "project",
            "email",
            unique=True,
            postgresql_where=text("email IS NOT NULL"),
        ),
        Index(
            "cloud_identity_users_phone",
            "project",
            "phone_number",
            unique=True,
            postgresql_where=text("phone_number IS NOT NULL"),
        ),
    )

    project: Mapped[str] = mapped_column(String(255), primary_key=True)
    local_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    email: Mapped[str | None] = mapped_column(String(320))
    email_verified: Mapped[bool] = mapped_column(server_default=text("false"))
    # The app's own hash (pwdlib), NULL for an account with no password.
    password_hash: Mapped[str | None] = mapped_column(Text)
    display_name: Mapped[str | None] = mapped_column(String(256))
    photo_url: Mapped[str | None] = mapped_column(Text)
    phone_number: Mapped[str | None] = mapped_column(String(32))
    disabled: Mapped[bool] = mapped_column(server_default=text("false"))
    valid_since: Mapped[int] = mapped_column(server_default=text("0"))
    custom_attributes: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    password_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CloudIdentityRefresh(Base):
    """A refresh token, kept as its SHA-256 hash only. It works until the account is removed, or
    until the account's `valid_since` passes its creation time."""

    __tablename__ = "cloud_identity_refresh"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    project: Mapped[str] = mapped_column(String(255))
    local_id: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CloudIdentityFactor(Base):
    """A second factor of an account. A TOTP secret is kept encrypted with the server's key. A
    row with no `enrolled_at` is an enrollment that is not finished yet, and it expires."""

    __tablename__ = "cloud_identity_factors"

    enrollment_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    project: Mapped[str] = mapped_column(String(255))
    local_id: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(16), server_default=text("'totp'"))
    display_name: Mapped[str | None] = mapped_column(String(256))
    secret: Mapped[bytes] = mapped_column(LargeBinary)
    session_hash: Mapped[str | None] = mapped_column(String(64))
    enrolled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The last 30 second step that a code used, so that the same code works once.
    last_step: Mapped[int] = mapped_column(server_default=text("-1"))


class CloudIdentityCode(Base):
    """A code of a mail or an admin link. Only its hash is kept. Used codes are marked, not kept
    for reuse."""

    __tablename__ = "cloud_identity_codes"

    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    project: Mapped[str] = mapped_column(String(255))
    email: Mapped[str] = mapped_column(String(320))
    local_id: Mapped[str | None] = mapped_column(String(128))
    request_type: Mapped[str] = mapped_column(String(40))
    new_email: Mapped[str | None] = mapped_column(String(320))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CloudIdentityAttempt(Base):
    """Wrong passwords and codes for one email in one project. Counted in a window; `locked_until`
    is set when the tries run out."""

    __tablename__ = "cloud_identity_attempts"

    project: Mapped[str] = mapped_column(String(255), primary_key=True)
    email: Mapped[str] = mapped_column(String(320), primary_key=True)
    failures: Mapped[int] = mapped_column(server_default=text("0"))
    window_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
