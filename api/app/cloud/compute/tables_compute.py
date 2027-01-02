"""Tables of the compute part: functions, their versions and aliases, and build projects and builds.

Each row belongs to one cloud, and the names are the cloud's own names. Code zips are kept in the
row, so a function is one transaction of the database, as every other cloud call is.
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
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class CloudFunction(Base):
    """A Lambda function. The row holds `$LATEST`: the config and code that the next publish
    copies."""

    __tablename__ = "cloud_functions"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    # Runtime, handler, memory, timeout, environment, architecture and the like, as one JSON object.
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # The zip of the code, and NULL for a function whose code is an image.
    code: Mapped[bytes | None] = mapped_column(LargeBinary)
    code_sha256: Mapped[str] = mapped_column(server_default=text("''"))
    code_size: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    # Changes with each update, as Lambda's RevisionId does.
    revision: Mapped[str] = mapped_column(server_default=text("''"))
    # Reserved concurrency. NULL means none is reserved.
    reserved: Mapped[int | None] = mapped_column(Integer)
    tags: Mapped[dict[str, str]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudFunctionVersion(Base):
    """A published version, numbered from 1. It is a copy that never changes."""

    __tablename__ = "cloud_function_versions"
    __table_args__ = (UniqueConstraint("function_id", "number"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    function_id: Mapped[int] = mapped_column(ForeignKey("cloud_functions.id", ondelete="CASCADE"))
    number: Mapped[int]
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    code: Mapped[bytes | None] = mapped_column(LargeBinary)
    code_sha256: Mapped[str] = mapped_column(server_default=text("''"))
    code_size: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    description: Mapped[str] = mapped_column(server_default=text("''"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudFunctionAlias(Base):
    """A name that points at one version, with an optional second version for a share of calls."""

    __tablename__ = "cloud_function_aliases"
    __table_args__ = (UniqueConstraint("function_id", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    function_id: Mapped[int] = mapped_column(ForeignKey("cloud_functions.id", ondelete="CASCADE"))
    name: Mapped[str]
    version: Mapped[str]
    description: Mapped[str] = mapped_column(server_default=text("''"))
    # Version number -> weight, as Lambda's AdditionalVersionWeights. Empty when there is none.
    routing: Mapped[dict[str, float]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    revision: Mapped[str] = mapped_column(server_default=text("''"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudBuildProject(Base):
    """A CodeBuild project. `next_number` is the number the next build of the project gets."""

    __tablename__ = "cloud_build_projects"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    tags: Mapped[dict[str, str]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    description: Mapped[str] = mapped_column(server_default=text("''"))
    next_number: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudBuild(Base):
    """One build. `config` is the project's settings as they were when the build started."""

    __tablename__ = "cloud_builds"
    __table_args__ = (UniqueConstraint("project_id", "idempotency_token"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    # The cloud's build ID: the project name, a colon, and a UUID.
    build_id: Mapped[str] = mapped_column(unique=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("cloud_build_projects.id", ondelete="CASCADE")
    )
    project_name: Mapped[str]
    number: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str]
    current_phase: Mapped[str] = mapped_column(server_default=text("'SUBMITTED'"))
    phases: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # The log of the build, cut to the limit in the settings. Read it from the database.
    logs: Mapped[str] = mapped_column(Text, server_default=text("''"))
    stop_requested: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    idempotency_token: Mapped[str | None]
    initiator: Mapped[str] = mapped_column(server_default=text("''"))
    started_at: Mapped[datetime] = mapped_column(server_default=func.now())
    ended_at: Mapped[datetime | None]
