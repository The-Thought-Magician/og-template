"""Tables of the network part for Azure. Zones and record sets are rows, because a change must hold
record by record and the DNS server reads them. The other resources keep their documents as JSON
and change them under a row lock, so two calls cannot interleave.

Each top-level name is unique on this server, across subscriptions and resource groups, in the
lower-case column `key`. Azure compares names without case, and our DNS server and our proxy
need one owner for each name.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base

EMPTY_OBJECT = text("'{}'::jsonb")


class AzureZone(Base):
    """A public DNS zone. `key` is the lower-case name without the final dot."""

    __tablename__ = "network_azure_zones"
    __table_args__ = (Index("ix_network_azure_zones_scope", "subscription", "resource_group"),)

    key: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    subscription: Mapped[str]
    resource_group: Mapped[str]
    location: Mapped[str]
    zone_type: Mapped[str] = mapped_column(server_default="Public")
    etag: Mapped[str]
    tags: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_OBJECT)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AzureRecordSet(Base):
    """A record set of one type at one name. `relative` is "@" for the zone apex, in lower case;
    `values` holds the record properties as Azure names them, such as ARecords."""

    __tablename__ = "network_azure_record_sets"

    zone: Mapped[str] = mapped_column(
        ForeignKey("network_azure_zones.key", ondelete="CASCADE"), primary_key=True
    )
    relative: Mapped[str] = mapped_column(primary_key=True)
    record_type: Mapped[str] = mapped_column(primary_key=True)
    ttl: Mapped[int] = mapped_column(BigInteger)
    values: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_OBJECT)
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, server_default=EMPTY_OBJECT
    )
    etag: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AzureService(Base):
    """An API Management service. Its gateway name is its `key`, so the gateway host is unique."""

    __tablename__ = "network_azure_api_services"
    __table_args__ = (
        Index("ix_network_azure_api_services_scope", "subscription", "resource_group"),
    )

    key: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    subscription: Mapped[str]
    resource_group: Mapped[str]
    location: Mapped[str]
    sku: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_OBJECT)
    properties: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_OBJECT)
    etag: Mapped[str]
    tags: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_OBJECT)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AzureApi(Base):
    """An API of a service, found by its path on the gateway."""

    __tablename__ = "network_azure_apis"
    __table_args__ = (UniqueConstraint("service", "path"),)

    service: Mapped[str] = mapped_column(
        ForeignKey("network_azure_api_services.key", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    path: Mapped[str]
    properties: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_OBJECT)
    etag: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AzureOperation(Base):
    """An operation of an API: its method and its URL template, as the gateway matches them."""

    __tablename__ = "network_azure_api_operations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["service", "api"],
            ["network_azure_apis.service", "network_azure_apis.key"],
            ondelete="CASCADE",
        ),
    )

    service: Mapped[str] = mapped_column(primary_key=True)
    api: Mapped[str] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    method: Mapped[str]
    url_template: Mapped[str]
    properties: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_OBJECT)
    etag: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AzureGateway(Base):
    """An Application Gateway. `properties` holds its listeners, pools, settings and rules as
    sent, checked by azure_appgw.py; `running` says whether the proxy serves its routes."""

    __tablename__ = "network_azure_gateways"
    __table_args__ = (Index("ix_network_azure_gateways_scope", "subscription", "resource_group"),)

    key: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    subscription: Mapped[str]
    resource_group: Mapped[str]
    location: Mapped[str]
    sku: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_OBJECT)
    properties: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_OBJECT)
    running: Mapped[bool] = mapped_column(server_default=text("true"))
    etag: Mapped[str]
    tags: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_OBJECT)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AzureOrder(Base):
    """An App Service certificate order. Its issued certificate is kept as DER, which is public.
    The key the authority made is not kept, because no listener of this server serves TLS yet."""

    __tablename__ = "network_azure_cert_orders"
    __table_args__ = (
        Index("ix_network_azure_cert_orders_scope", "subscription", "resource_group"),
    )

    key: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    subscription: Mapped[str]
    resource_group: Mapped[str]
    location: Mapped[str]
    names: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    properties: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_OBJECT)
    serial: Mapped[str] = mapped_column(server_default="")
    not_after: Mapped[datetime | None]
    etag: Mapped[str]
    tags: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_OBJECT)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AzureAuthority(Base):
    """The root of our own certificate authority: one row. Its key is kept encrypted with
    CLOUD_SECRET, through auth.box, as the access keys are."""

    __tablename__ = "network_azure_authority"

    id: Mapped[str] = mapped_column(primary_key=True)
    cert_pem: Mapped[str]
    key_enc: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
