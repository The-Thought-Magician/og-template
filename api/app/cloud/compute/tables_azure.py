"""Tables of the Azure function apps: the apps, their functions, and their keys.

Azure's names are case-insensitive, so every name has a lower-case copy (`*_key`) that is unique
and used for lookups. The name as sent is kept for the answers. Secret values (keys and app
settings) are stored encrypted with the server's secret, never in plain text.
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Identity,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models import Base


class CloudFunctionApp(Base):
    """A function app of Azure Functions. `settings_box` holds the app settings, encrypted."""

    __tablename__ = "cloud_function_apps"
    __table_args__ = (UniqueConstraint("subscription_id", "resource_group_key", "name_key"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    subscription_id: Mapped[str] = mapped_column(String(36))
    resource_group: Mapped[str] = mapped_column(String(90))
    resource_group_key: Mapped[str] = mapped_column(String(90))
    name: Mapped[str] = mapped_column(String(60))
    name_key: Mapped[str] = mapped_column(String(60))
    location: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(64))
    https_only: Mapped[bool] = mapped_column(Boolean, server_default="false")
    state: Mapped[str] = mapped_column(String(16), server_default="Running")
    tags: Mapped[dict[str, str]] = mapped_column(JSONB, server_default="{}")
    settings_box: Mapped[str] = mapped_column(Text, server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    functions: Mapped[list["AzureFunction"]] = relationship(
        back_populates="app", cascade="all, delete-orphan", passive_deletes=True
    )
    secrets: Mapped[list["CloudFunctionSecret"]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True
    )


class AzureFunction(Base):
    """One function of an app. `config` and `files` are the bodies the client sent, as JSON."""

    __tablename__ = "cloud_azure_functions"
    __table_args__ = (UniqueConstraint("app_id", "name_key"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    app_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cloud_function_apps.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(128))
    name_key: Mapped[str] = mapped_column(String(128))
    language: Mapped[str] = mapped_column(String(32), server_default="")
    is_disabled: Mapped[bool] = mapped_column(Boolean, server_default="false")
    config: Mapped[dict[str, object]] = mapped_column(JSONB, server_default="{}")
    files: Mapped[dict[str, str]] = mapped_column(JSONB, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    app: Mapped[CloudFunctionApp] = relationship(back_populates="functions")


class CloudFunctionSecret(Base):
    """A key of the host or of one function. `scope` is `host` or `function:<name_key>`, and
    `kind` is `masterKey`, `functionKeys`, `systemKeys` or `key`. `value_box` is encrypted."""

    __tablename__ = "cloud_function_secrets"
    __table_args__ = (UniqueConstraint("app_id", "scope", "kind", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    app_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cloud_function_apps.id", ondelete="CASCADE"), index=True
    )
    scope: Mapped[str] = mapped_column(String(160))
    kind: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(128))
    value_box: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
