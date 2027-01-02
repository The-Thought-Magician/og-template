"""Tables of the network part for Oracle Cloud. Each resource keeps its document as JSON in the
shape Oracle returns it, and every row names the tenancy that owns it, so a key sees only its own
tenancy. Record sets are rows, because a change must hold each record set under a row lock.
The certificate's private key is kept encrypted with the server's own key, never in clear."""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base

EMPTY_JSON = text("'{}'::jsonb")
EMPTY_LIST = text("'[]'::jsonb")


class NetworkOracleGateway(Base):
    """An API Gateway gateway. `doc` is the gateway as Oracle returns it, with its locks."""

    __tablename__ = "network_oracle_gateways"

    id: Mapped[str] = mapped_column(primary_key=True)
    tenancy: Mapped[str] = mapped_column(index=True)
    doc: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_JSON)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class NetworkOracleDeployment(Base):
    """A deployment of a gateway: its path prefix and its routes. The proxy reads the routes of
    each deployment whose state is ACTIVE, through oracle_proxy.py."""

    __tablename__ = "network_oracle_deployments"

    id: Mapped[str] = mapped_column(primary_key=True)
    tenancy: Mapped[str] = mapped_column(index=True)
    gateway_id: Mapped[str] = mapped_column(index=True)
    doc: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_JSON)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class NetworkOracleBalancer(Base):
    """A load balancer. `doc` holds its backend sets, backends, listeners and hostnames, as
    Oracle nests them; a change writes the whole document under a row lock."""

    __tablename__ = "network_oracle_balancers"
    __table_args__ = (UniqueConstraint("tenancy", "name", name="uq_network_oracle_balancer_name"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    tenancy: Mapped[str] = mapped_column(index=True)
    name: Mapped[str]
    doc: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_JSON)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class NetworkOracleZone(Base):
    """A DNS zone. `serial` goes up by one with each change of its records."""

    __tablename__ = "network_oracle_zones"
    __table_args__ = (UniqueConstraint("name", name="uq_network_oracle_zone_name"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    tenancy: Mapped[str] = mapped_column(index=True)
    name: Mapped[str] = mapped_column(index=True)
    serial: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    doc: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_JSON)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class NetworkOracleRecord(Base):
    """A record set: every record of one name and one type in one zone. `rdata` holds the values
    in the form the DNS server answers with, and `record_hash` changes with them."""

    __tablename__ = "network_oracle_records"
    __table_args__ = (
        UniqueConstraint("zone_id", "domain", "rtype", name="uq_network_oracle_record"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    zone_id: Mapped[str] = mapped_column(index=True)
    domain: Mapped[str]
    rtype: Mapped[str]
    ttl: Mapped[int]
    rdata: Mapped[list[str]] = mapped_column(JSONB, server_default=EMPTY_LIST)
    record_hash: Mapped[str]
    rrset_version: Mapped[str]


class NetworkOracleCertificate(Base):
    """A certificate of our authority or an imported one. `doc` is the public part; `secret`
    holds the private key encrypted with the server's key, and is never returned."""

    __tablename__ = "network_oracle_certificates"
    __table_args__ = (UniqueConstraint("tenancy", "name", name="uq_network_oracle_cert_name"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    tenancy: Mapped[str] = mapped_column(index=True)
    name: Mapped[str]
    doc: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_JSON)
    secret: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_JSON)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class NetworkOracleWork(Base):
    """A work request of a gateway or load balancer change. The changes here finish at once,
    so a row is written as SUCCEEDED, with no errors and its log lines."""

    __tablename__ = "network_oracle_work"

    id: Mapped[str] = mapped_column(primary_key=True)
    tenancy: Mapped[str] = mapped_column(index=True)
    operation: Mapped[str]
    resource_id: Mapped[str] = mapped_column(index=True)
    status: Mapped[str]
    doc: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=EMPTY_JSON)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
