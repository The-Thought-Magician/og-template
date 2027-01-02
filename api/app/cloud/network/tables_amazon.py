"""Tables of the network part for Amazon. API gateways, load balancers and target groups keep
their documents as JSON, and change them under a row lock, so two calls cannot interleave. Zones
and records are rows, because a change batch must hold record by record."""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Index, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class NetworkApi(Base):
    """An API Gateway API, REST (`kind` rest) or HTTP (`kind` http). `doc` holds its resources or
    routes, integrations, deployments and stages; see amazon_rest.py and amazon_http.py."""

    __tablename__ = "network_amazon_apis"

    id: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str]
    name: Mapped[str]
    description: Mapped[str | None]
    doc: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    tags: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class NetworkLoadBalancer(Base):
    """An application load balancer. `doc` holds its subnets, attributes, listeners and rules;
    the listeners and rules are read by the proxy through amazon_routes.py."""

    __tablename__ = "network_amazon_load_balancers"

    arn: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    dns_name: Mapped[str] = mapped_column(unique=True)
    doc: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    tags: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class NetworkTargetGroup(Base):
    """A target group: its protocol, port and health settings, its targets and its attributes."""

    __tablename__ = "network_amazon_target_groups"

    arn: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    doc: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    tags: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class NetworkCertificate(Base):
    """A certificate of our authority or an imported one. Only the certificate and its chain are
    kept: ACM never shows a private key, so none is kept here either."""

    __tablename__ = "network_amazon_certificates"

    arn: Mapped[str] = mapped_column(primary_key=True)
    domain: Mapped[str]
    names: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    kind: Mapped[str]
    certificate_pem: Mapped[str]
    chain_pem: Mapped[str] = mapped_column(server_default="")
    serial: Mapped[str]
    not_before: Mapped[datetime]
    not_after: Mapped[datetime]
    transparency: Mapped[str] = mapped_column(server_default="DISABLED")
    idempotency: Mapped[str | None]
    tags: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class NetworkZone(Base):
    """A public hosted zone. `name` ends with a dot, as Route 53 keeps it."""

    __tablename__ = "network_amazon_zones"

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(index=True)
    caller_reference: Mapped[str] = mapped_column(unique=True)
    comment: Mapped[str | None]
    tags: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class NetworkRecord(Base):
    """One record set of a zone: a name, a type, a TTL and its values. A name has one set per
    type; Route 53's weighted and failover sets are refused, so no set identifier is kept."""

    __tablename__ = "network_amazon_records"
    __table_args__ = (
        UniqueConstraint("zone_id", "name", "type", name="network_amazon_records_set"),
        Index("network_amazon_records_zone", "zone_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    zone_id: Mapped[str]
    name: Mapped[str]
    type: Mapped[str]
    ttl: Mapped[int | None]
    values: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))


class NetworkChange(Base):
    """A change batch of a zone, kept so that GetChange can answer for it."""

    __tablename__ = "network_amazon_changes"

    id: Mapped[str] = mapped_column(primary_key=True)
    zone_id: Mapped[str] = mapped_column(index=True)
    comment: Mapped[str | None]
    submitted_at: Mapped[datetime] = mapped_column(server_default=func.now())


__all__ = [
    "NetworkApi",
    "NetworkCertificate",
    "NetworkChange",
    "NetworkLoadBalancer",
    "NetworkRecord",
    "NetworkTargetGroup",
    "NetworkZone",
]
