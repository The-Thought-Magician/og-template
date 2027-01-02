"""Tables of the network part for Google Cloud. Every resource keeps its document as JSON in one
table, found by service, project, location, collection, parent and name, so that a call reads
and changes one row under a row lock. Record sets are rows of their own, because the DNS server
reads them by zone, and a change batch must hold record by record. Private keys of certificates
are sealed with CLOUD_SECRET and kept in their own table, never in a document."""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, ForeignKey, Index, LargeBinary, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class NetworkGoogleResource(Base):
    """A Google network resource or operation. `service` is dns, compute, apigateway or
    certificatemanager; `collection` is the plural name of the resource in the REST address, and
    `parent` is the name of the resource it belongs to (a zone, an API, a certificate map)."""

    __tablename__ = "network_google_resources"
    __table_args__ = (
        UniqueConstraint(
            "service",
            "project",
            "location",
            "collection",
            "parent",
            "name",
            name="uq_network_google_resource",
        ),
        Index("ix_network_google_resource_scope", "service", "project", "location", "collection"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    service: Mapped[str]
    project: Mapped[str]
    # `global` for global resources, the cloud's location for regional ones, a zone for zonal.
    location: Mapped[str]
    collection: Mapped[str]
    parent: Mapped[str] = mapped_column(server_default=text("''"))
    name: Mapped[str]
    body: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # Counted up by each change; the answer carries it as the fingerprint of the document.
    version: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class NetworkGoogleRecord(Base):
    """One record set of a Cloud DNS zone. `rrdatas` holds the data strings as Cloud DNS writes
    them, and `ttl` is in seconds."""

    __tablename__ = "network_google_records"
    __table_args__ = (
        UniqueConstraint("project", "zone", "name", "type", name="uq_network_google_record"),
        Index("ix_network_google_record_zone", "project", "zone"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    project: Mapped[str]
    zone: Mapped[str]
    name: Mapped[str]
    type: Mapped[str]
    ttl: Mapped[int]
    rrdatas: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))


class NetworkGoogleSealed(Base):
    """The private key of a certificate, sealed with CLOUD_SECRET. One row per certificate, and
    it goes when the certificate goes."""

    __tablename__ = "network_google_sealed"

    resource_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("network_google_resources.id", ondelete="CASCADE"), primary_key=True
    )
    sealed: Mapped[bytes] = mapped_column(LargeBinary)
