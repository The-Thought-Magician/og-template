"""Tables of the Entra identity calls: the applications of this server and their client secrets.

The secret text is shown once, when it is made. Only its encrypted form is kept, because the
token address must compare a client's secret with the stored one.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    ForeignKey,
    Index,
    LargeBinary,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class EntraApp(Base):
    """An application registration. `id` is the object id; `app_id` is the client id."""

    __tablename__ = "entra_apps"
    __table_args__ = (UniqueConstraint("app_id", name="entra_apps_app_id_key"),)

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    app_id: Mapped[str] = mapped_column(Text)
    display_name: Mapped[str] = mapped_column(Text)
    sign_in_audience: Mapped[str] = mapped_column(Text, server_default=text("'AzureADMyOrg'"))
    identifier_uris: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    created_at: Mapped[datetime]


class EntraAppSecret(Base):
    """A client secret of an application. `secret` is Fernet-encrypted with the server secret."""

    __tablename__ = "entra_app_secrets"

    key_id: Mapped[str] = mapped_column(Text, primary_key=True)
    app_object_id: Mapped[str] = mapped_column(
        ForeignKey("entra_apps.id", ondelete="CASCADE"), index=True
    )
    display_name: Mapped[str] = mapped_column(Text, server_default=text("''"))
    hint: Mapped[str] = mapped_column(Text)
    start_at: Mapped[datetime]
    end_at: Mapped[datetime]
    secret: Mapped[bytes] = mapped_column(LargeBinary)


def new_id() -> str:
    return str(uuid.uuid4())


class EntraUser(Base):
    """A user of the directory. The password is kept only as the app's password hash."""

    __tablename__ = "entra_users"
    __table_args__ = (UniqueConstraint("user_principal_name", name="entra_users_upn_key"),)

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    user_principal_name: Mapped[str] = mapped_column(Text)
    display_name: Mapped[str] = mapped_column(Text, server_default=text("''"))
    mail_nickname: Mapped[str] = mapped_column(Text, server_default=text("''"))
    account_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    password_hash: Mapped[str | None] = mapped_column(Text)
    force_change: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    password_policies: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime]


class EntraGroup(Base):
    """A group. Microsoft 365 groups (`Unified` in group_types) take only users as members."""

    __tablename__ = "entra_groups"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    display_name: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    mail_nickname: Mapped[str] = mapped_column(Text, server_default=text("''"))
    mail_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    security_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    group_types: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    created_at: Mapped[datetime]


class EntraServicePrincipal(Base):
    """The service principal of an application of this tenant. `app_id` is the application's client
    id."""

    __tablename__ = "entra_service_principals"
    __table_args__ = (UniqueConstraint("app_id", name="entra_sp_app_id_key"),)

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    app_id: Mapped[str] = mapped_column(Text)
    display_name: Mapped[str] = mapped_column(Text, server_default=text("''"))
    account_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    sign_in_audience: Mapped[str] = mapped_column(Text, server_default=text("'AzureADMyOrg'"))
    created_at: Mapped[datetime]


class EntraGroupMember(Base):
    """A member or an owner of a group. `member_id` is the object id of a user, a group or a service
    principal."""

    __tablename__ = "entra_group_members"

    group_id: Mapped[str] = mapped_column(
        ForeignKey("entra_groups.id", ondelete="CASCADE"), primary_key=True
    )
    member_id: Mapped[str] = mapped_column(Text, primary_key=True)
    role: Mapped[str] = mapped_column(Text, primary_key=True)  # "member" or "owner"
    kind: Mapped[str] = mapped_column(Text)  # "user", "group" or "servicePrincipal"
    added_at: Mapped[datetime]
    __table_args__ = (Index("entra_group_members_member_idx", "member_id"),)


class EntraChange(Base):
    """The change log behind the delta calls: one row for each create, update or delete.

    `seq` only grows, so a delta token is a position in this log.
    """

    __tablename__ = "entra_changes"

    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(Text)  # "users", "groups" or "servicePrincipals"
    object_id: Mapped[str] = mapped_column(Text)
    removed: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    at: Mapped[datetime]
    # For a membership change: the member and the role ("member" or "owner"); the group is
    # object_id.
    member_id: Mapped[str | None] = mapped_column(Text)
    role: Mapped[str | None] = mapped_column(Text)
    __table_args__ = (Index("entra_changes_kind_seq_idx", "kind", "seq"),)


class EntraDeletedItem(Base):
    """A deleted application, group, user or service principal, kept for 30 days so that it can be
    restored.

    `snapshot` is the row as JSON; the encrypted client secrets are in it as base64 text.
    """

    __tablename__ = "entra_deleted_items"
    __table_args__ = (Index("entra_deleted_items_at_idx", "deleted_at"),)

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    kind: Mapped[str] = mapped_column(
        Text
    )  # "applications", "groups", "users" or "servicePrincipals"
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    deleted_at: Mapped[datetime]


class EntraExtensionProperty(Base):
    """A directory extension of an application. `name` is the full name Graph gives it."""

    __tablename__ = "entra_extension_properties"
    __table_args__ = (
        UniqueConstraint("app_object_id", "name", name="entra_extension_properties_name_key"),
        Index("entra_extension_properties_app_idx", "app_object_id"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    app_object_id: Mapped[str] = mapped_column(ForeignKey("entra_apps.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(Text)
    data_type: Mapped[str] = mapped_column(Text)
    is_multi_valued: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    target_objects: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    created_at: Mapped[datetime]


class EntraDirectoryRole(Base):
    """An activated directory role. `role_template_id` is the built-in template it came from; one
    role per template."""

    __tablename__ = "entra_directory_roles"
    __table_args__ = (
        UniqueConstraint("role_template_id", name="entra_directory_roles_template_key"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    role_template_id: Mapped[str] = mapped_column(Text)
    display_name: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text, server_default=text("''"))
    created_at: Mapped[datetime]


class EntraRoleMember(Base):
    """A member of a directory role: a user or a service principal (groups are refused; see the
    docs)."""

    __tablename__ = "entra_role_members"

    role_id: Mapped[str] = mapped_column(
        ForeignKey("entra_directory_roles.id", ondelete="CASCADE"), primary_key=True
    )
    member_id: Mapped[str] = mapped_column(Text, primary_key=True)
    kind: Mapped[str] = mapped_column(Text)  # "user" or "servicePrincipal"
    added_at: Mapped[datetime]

    __table_args__ = (Index("entra_role_members_member_idx", "member_id"),)
