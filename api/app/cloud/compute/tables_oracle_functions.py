"""Tables of the Oracle Functions part: applications, functions and work requests.

Each row keeps the columns the calls filter and sort by, and the rest of the cloud's object as one
JSON body, so a new field of the cloud's object needs no new column. The ids are OCIDs that this
server makes, and they are never reused.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import ForeignKey
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class OracleFunctionApp(Base):
    __tablename__ = "oracle_function_apps"

    id: Mapped[str] = mapped_column(primary_key=True)
    compartment_id: Mapped[str] = mapped_column(index=True)
    display_name: Mapped[str] = mapped_column(index=True)
    lifecycle_state: Mapped[str]
    # The config, shape, tags and other fields of the application, as the cloud sends them.
    body: Mapped[dict[str, Any]] = mapped_column(JSONB)
    time_created: Mapped[datetime]
    time_updated: Mapped[datetime]


class OracleFunction(Base):
    __tablename__ = "oracle_functions"

    id: Mapped[str] = mapped_column(primary_key=True)
    application_id: Mapped[str] = mapped_column(ForeignKey("oracle_function_apps.id"), index=True)
    display_name: Mapped[str] = mapped_column(index=True)
    lifecycle_state: Mapped[str]
    body: Mapped[dict[str, Any]] = mapped_column(JSONB)
    time_created: Mapped[datetime]
    time_updated: Mapped[datetime]


class OracleFunctionWork(Base):
    """A work request. Changes here finish in the call that makes them, so each row is done."""

    __tablename__ = "oracle_function_work"

    id: Mapped[str] = mapped_column(primary_key=True)
    compartment_id: Mapped[str] = mapped_column(index=True)
    operation: Mapped[str]
    resource_id: Mapped[str]
    status: Mapped[str]
    time_accepted: Mapped[datetime]
    time_finished: Mapped[datetime]
