"""Tables of Amazon Cognito on this machine: user pools, their clients, users, groups, codes,
refresh sessions, identity pools and identities.

Secrets are kept encrypted with CLOUD_SECRET (app/cloud/auth.py `box`): the signing key of a pool,
a client secret and a TOTP seed. Codes and refresh tokens are kept only as HMAC or SHA-256 digests,
so a database read does not give a usable code or token.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import ForeignKey, LargeBinary, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class CognitoPool(Base):
    """A user pool. `config` holds the settings as Cognito names them (Policies, Schema, ...)."""

    __tablename__ = "cloud_cognito_pools"

    # The pool id, as `<region>_<9 letters or digits>`.
    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    # The CloudKey that made the pool. Its admin calls see only pools it made.
    owner_key: Mapped[str]
    config: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    # The RSA key that signs the pool's tokens, encrypted. Its public half is in the open.
    key_id: Mapped[str]
    signing_key: Mapped[bytes] = mapped_column(LargeBinary)
    public_key: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CognitoClient(Base):
    """An app client of a user pool. `secret` is set only when the client was made with one."""

    __tablename__ = "cloud_cognito_clients"

    # The client id: 26 letters and digits, as Cognito gives them.
    id: Mapped[str] = mapped_column(primary_key=True)
    pool_id: Mapped[str] = mapped_column(ForeignKey("cloud_cognito_pools.id", ondelete="CASCADE"))
    name: Mapped[str]
    config: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    secret: Mapped[bytes | None] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CognitoUser(Base):
    """A user of a pool. `username` is the name given at sign-up or by an admin."""

    __tablename__ = "cloud_cognito_users"
    __table_args__ = (UniqueConstraint("pool_id", "username"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    pool_id: Mapped[str] = mapped_column(ForeignKey("cloud_cognito_pools.id", ondelete="CASCADE"))
    username: Mapped[str]
    # The user's id that the tokens carry as `sub`. A UUID.
    sub: Mapped[str] = mapped_column(index=True)
    password_hash: Mapped[str | None]
    # UNCONFIRMED, CONFIRMED, FORCE_CHANGE_PASSWORD or RESET_REQUIRED, as UserStatusType names them.
    status: Mapped[str]
    enabled: Mapped[bool] = mapped_column(server_default=text("true"))
    attributes: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    # The TOTP seed, encrypted. `mfa_on` says whether a code is asked at sign-in.
    mfa_secret: Mapped[bytes | None] = mapped_column(LargeBinary)
    mfa_on: Mapped[bool] = mapped_column(server_default=text("false"))
    # True once a code from the seed has been checked, so a seed set up and not checked is not used.
    mfa_verified: Mapped[bool] = mapped_column(server_default=text("false"))
    # The last time step a code was used at, so that one code is not taken twice.
    mfa_step: Mapped[int | None]
    failed_tries: Mapped[int] = mapped_column(server_default=text("0"))
    locked_until: Mapped[datetime | None]
    # Tokens issued before this time are refused, after a global sign-out.
    tokens_valid_from: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CognitoGroup(Base):
    __tablename__ = "cloud_cognito_groups"
    __table_args__ = (UniqueConstraint("pool_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    pool_id: Mapped[str] = mapped_column(ForeignKey("cloud_cognito_pools.id", ondelete="CASCADE"))
    name: Mapped[str]
    # Description, RoleArn and Precedence, as the group type names them.
    config: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CognitoMember(Base):
    """One user in one group of a pool. `sub` is the user's id."""

    __tablename__ = "cloud_cognito_members"
    __table_args__ = (UniqueConstraint("pool_id", "group_name", "sub"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    pool_id: Mapped[str] = mapped_column(ForeignKey("cloud_cognito_pools.id", ondelete="CASCADE"))
    group_name: Mapped[str]
    sub: Mapped[str]


class CognitoCode(Base):
    """A code sent to a user, for sign-up, a password reset or an attribute.

    Only its HMAC is kept."""

    __tablename__ = "cloud_cognito_codes"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    pool_id: Mapped[str] = mapped_column(ForeignKey("cloud_cognito_pools.id", ondelete="CASCADE"))
    sub: Mapped[str] = mapped_column(index=True)
    purpose: Mapped[str]
    digest: Mapped[str]
    expires_at: Mapped[datetime]
    attempts: Mapped[int] = mapped_column(server_default=text("0"))
    used: Mapped[bool] = mapped_column(server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CognitoSession(Base):
    """A refresh token's record. Only the SHA-256 of the token is kept."""

    __tablename__ = "cloud_cognito_sessions"

    id: Mapped[str] = mapped_column(primary_key=True)
    pool_id: Mapped[str] = mapped_column(ForeignKey("cloud_cognito_pools.id", ondelete="CASCADE"))
    client_id: Mapped[str]
    sub: Mapped[str] = mapped_column(index=True)
    digest: Mapped[str] = mapped_column(unique=True)
    expires_at: Mapped[datetime]
    revoked: Mapped[bool] = mapped_column(server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CognitoIdentityPool(Base):
    """An identity pool. `config` holds Cognito's settings; `roles` and `role_mappings` hold the
    role ARNs as they were given."""

    __tablename__ = "cloud_cognito_identity_pools"

    # The pool id, as `<region>:<uuid>`.
    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    owner_key: Mapped[str]
    config: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    roles: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    role_mappings: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    # The key that signs the OpenID tokens of this pool, encrypted; its public half is in the open.
    key_id: Mapped[str]
    signing_key: Mapped[bytes] = mapped_column(LargeBinary)
    public_key: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CognitoIdentity(Base):
    """An identity of an identity pool. `logins` maps each login provider to the user's id there."""

    __tablename__ = "cloud_cognito_identities"

    # The identity id, as `<region>:<uuid>`.
    id: Mapped[str] = mapped_column(primary_key=True)
    pool_id: Mapped[str] = mapped_column(
        ForeignKey("cloud_cognito_identity_pools.id", ondelete="CASCADE"), index=True
    )
    logins: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())
