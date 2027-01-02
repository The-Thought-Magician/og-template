"""Tables of the Google Cloud Functions and Cloud Build calls, on Base of app.models.

A row keeps the resource as the client sent it, in JSON, so the answer has the fields the client
wrote. Output fields (state, times, URLs) are columns, so they can be read and set apart.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, Identity, LargeBinary, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class GoogleFunction(Base):
    """A 2nd gen function of one project and location. `body` is the function as it was sent."""

    __tablename__ = "cloud_google_functions"
    __table_args__ = (UniqueConstraint("project", "location", "function_id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    project: Mapped[str]
    location: Mapped[str]
    function_id: Mapped[str]
    # DEPLOYING, ACTIVE, FAILED or DELETING, as Google names them.
    state: Mapped[str]
    body: Mapped[dict[str, Any]]
    # The build that makes this function's image, by its ID. Empty when none is running.
    build_id: Mapped[str] = mapped_column(server_default=text("''"))
    create_time: Mapped[datetime]
    update_time: Mapped[datetime]


class GoogleBuild(Base):
    """A Cloud Build build of one project and location. `body` is the build as it was sent."""

    __tablename__ = "cloud_google_builds"
    __table_args__ = (UniqueConstraint("project", "location", "build_id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    project: Mapped[str]
    location: Mapped[str] = mapped_column(server_default=text("'global'"))
    build_id: Mapped[str]
    # QUEUED, WORKING, SUCCESS, FAILURE, INTERNAL_ERROR, TIMEOUT or CANCELLED, as Google names them.
    status: Mapped[str]
    # The function this build makes the image of, by its function_id. Empty for a plain build.
    function_id: Mapped[str] = mapped_column(server_default=text("''"))
    # The name prefix of the key that made a plain build, which has no name to check instead.
    owner_prefix: Mapped[str] = mapped_column(server_default=text("''"))
    body: Mapped[dict[str, Any]]
    cancel_requested: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    create_time: Mapped[datetime]
    start_time: Mapped[datetime | None]
    finish_time: Mapped[datetime | None]
    # The log of the build's steps, cut to the limit in the settings. Cloud Build keeps its log in a
    # bucket,
    # which this machine does not have, so the log is kept here.
    logs: Mapped[str] = mapped_column(Text, server_default=text("''"))


class CloudOperation(Base):
    """A long-running operation of the functions or builds calls, kept until the client reads it."""

    __tablename__ = "cloud_operations"
    __table_args__ = (UniqueConstraint("api", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    # `functions` or `cloudbuild`: the API the operation belongs to.
    api: Mapped[str]
    name: Mapped[str]
    done: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    metadata_json: Mapped[dict[str, Any]]
    response: Mapped[dict[str, Any] | None]
    error: Mapped[dict[str, Any] | None]
    create_time: Mapped[datetime]


class CloudFunctionUpload(Base):
    """A source archive sent to an upload URL. The token in the URL is the only key to it."""

    __tablename__ = "cloud_function_uploads"

    token: Mapped[str] = mapped_column(primary_key=True)
    project: Mapped[str]
    location: Mapped[str]
    data: Mapped[bytes | None] = mapped_column(LargeBinary)
    size: Mapped[int] = mapped_column(server_default=text("0"))
    # When the upload is removed. None once a function or build uses it: then it is kept with them.
    expires_at: Mapped[datetime | None]
