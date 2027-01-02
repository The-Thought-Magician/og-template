"""Tables of the Oracle IAM calls, on `Base` of app.models.

Every row belongs to one tenancy, which is the tenancy OCID of the key that made it, so one
tenancy never sees another's users. A row's OCID is its cloud's prefix and its row number, so an
OCID made by another cloud's calls is not found here.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    ForeignKey,
    Identity,
    Integer,
    LargeBinary,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class OciUser(Base):
    """An IAM user. `ui_password_hash` is the console password, hashed with the app's hasher."""

    __tablename__ = "cloud_oci_users"
    __table_args__ = (UniqueConstraint("tenancy", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenancy: Mapped[str]
    name: Mapped[str]
    description: Mapped[str] = mapped_column(server_default=text("''"))
    email: Mapped[str | None]
    db_user_name: Mapped[str | None]
    blocked: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    # The four capabilities of the user, as the cloud names them.
    capabilities: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    # Freeform and defined tags: {"freeform": {...}, "defined": {...}}.
    tags: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    ui_password_hash: Mapped[str | None]
    ui_password_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class OciGroup(Base):
    """An IAM group. Names are unique in the tenancy, as the cloud's are."""

    __tablename__ = "cloud_oci_groups"
    __table_args__ = (UniqueConstraint("tenancy", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenancy: Mapped[str]
    name: Mapped[str]
    description: Mapped[str] = mapped_column(server_default=text("''"))
    tags: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class OciMembership(Base):
    """A user in a group. Deleting the user or the group deletes the membership with it."""

    __tablename__ = "cloud_oci_memberships"
    __table_args__ = (UniqueConstraint("user_id", "group_id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenancy: Mapped[str]
    user_id: Mapped[int] = mapped_column(ForeignKey("cloud_oci_users.id", ondelete="CASCADE"))
    group_id: Mapped[int] = mapped_column(ForeignKey("cloud_oci_groups.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class OciPolicy(Base):
    """A policy: its statements are kept as the text the caller sent, after the checks of
    oracle_shape."""

    __tablename__ = "cloud_oci_policies"
    __table_args__ = (UniqueConstraint("tenancy", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenancy: Mapped[str]
    compartment: Mapped[str]
    name: Mapped[str]
    description: Mapped[str] = mapped_column(server_default=text("''"))
    statements: Mapped[list[str]] = mapped_column(server_default=text("'[]'::jsonb"))
    version_date: Mapped[datetime | None]
    tags: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class OciCredential(Base):
    """A credential of a user: an API key, an auth token, a customer secret key, an SMTP, a
    database, a Swift or an OAuth client credential.

    `kind` names the cloud's type. `secret_hash` is the SHA-256 of a random token, or the app's
    password hash for a password the caller sent. A token or password is shown once, by the call
    that made it, and is never read back. For an API key, `fingerprint` and `public_pem` are set
    and the key is also a row of the keys table, so the signature check finds it.
    """

    __tablename__ = "cloud_oci_credentials"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenancy: Mapped[str]
    user_id: Mapped[int] = mapped_column(ForeignKey("cloud_oci_users.id", ondelete="CASCADE"))
    kind: Mapped[str]
    description: Mapped[str] = mapped_column(server_default=text("''"))
    display_name: Mapped[str] = mapped_column(server_default=text("''"))
    # The fingerprint of an API key, and '' for every other kind.
    fingerprint: Mapped[str] = mapped_column(server_default=text("''"))
    public_pem: Mapped[str | None]
    secret_hash: Mapped[str | None]
    inactive: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    expires_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class OciMfaDevice(Base):
    """An MFA TOTP device of a user. The seed is sealed with the server's key, and the device
    counts wrong codes, locks after `lock_failures` of them, and remembers the last time step it
    accepted so that one code works only once."""

    __tablename__ = "cloud_oci_mfa_devices"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    tenancy: Mapped[str]
    user_id: Mapped[int] = mapped_column(ForeignKey("cloud_oci_users.id", ondelete="CASCADE"))
    seed_sealed: Mapped[bytes | None] = mapped_column(LargeBinary)
    activated: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    failures: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    locked_until: Mapped[datetime | None]
    last_step: Mapped[int] = mapped_column(BigInteger, server_default=text("-1"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())
