"""Tables of the Lambda extras: layers, event source mappings and function URLs.

A layer version is a copy that never changes, and it is kept even when it is removed from the list,
so a function that uses it still runs. Names are the cloud's own names.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    ForeignKey,
    Identity,
    LargeBinary,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class CloudLayer(Base):
    """A layer: a name, and its versions. The versions are numbered from 1."""

    __tablename__ = "cloud_layers"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudLayerVersion(Base):
    """One version of a layer: its zip, its compatible runtimes and architectures, and its text."""

    __tablename__ = "cloud_layer_versions"
    __table_args__ = (UniqueConstraint("layer_id", "number"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    layer_id: Mapped[int] = mapped_column(ForeignKey("cloud_layers.id", ondelete="CASCADE"))
    number: Mapped[int]
    description: Mapped[str] = mapped_column(server_default=text("''"))
    code: Mapped[bytes] = mapped_column(LargeBinary)
    code_sha256: Mapped[str]
    code_size: Mapped[int] = mapped_column(BigInteger)
    runtimes: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    architectures: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    license_info: Mapped[str] = mapped_column(server_default=text("''"))
    # A removed version is hidden from the calls that list or read it, and its zip stays for the
    # functions that use it.
    removed: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudEventSourceMapping(Base):
    """A mapping from one queue to one function. `config` holds the settings the mapping was made
    with."""

    __tablename__ = "cloud_event_mappings"
    # One mapping per queue and function and qualifier: two creates at once cannot both be kept.
    __table_args__ = (UniqueConstraint("source_arn", "function_name", "qualifier"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    uuid: Mapped[str] = mapped_column(unique=True)
    function_name: Mapped[str]
    # The qualifier the mapping calls: an alias, a number, or empty for the function itself.
    qualifier: Mapped[str] = mapped_column(server_default=text("''"))
    source_arn: Mapped[str]
    queue_name: Mapped[str]
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    enabled: Mapped[bool] = mapped_column(server_default=text("true"))
    state_reason: Mapped[str] = mapped_column(server_default=text("''"))
    last_result: Mapped[str] = mapped_column(server_default=text("''"))
    last_modified: Mapped[datetime] = mapped_column(server_default=func.now())
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudFunctionUrl(Base):
    """The public address of a function, for one qualifier: an ID in the path and the rules of the
    address."""

    __tablename__ = "cloud_function_urls"
    __table_args__ = (UniqueConstraint("function_name", "qualifier"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    url_id: Mapped[str] = mapped_column(unique=True)
    function_name: Mapped[str]
    # Empty when the address is for the function itself, not for a qualifier.
    qualifier: Mapped[str] = mapped_column(server_default=text("''"))
    auth_type: Mapped[str]
    invoke_mode: Mapped[str] = mapped_column(server_default=text("'BUFFERED'"))
    cors: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())
