"""Tables of asynchronous Lambda calls: a function's event invoke config, and the queue of calls
waiting to run.

A queued call is kept until it succeeds, or until its retries, its age limit or its failure
destination
end it. The queue is in Postgres, so a restart of the server does not lose a call.
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    DateTime,
    Identity,
    Integer,
    LargeBinary,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class CloudEventInvokeConfig(Base):
    """The retries, the age limit and the destinations of one qualifier of a function. A None value
    means the default."""

    __tablename__ = "cloud_event_invoke_configs"
    __table_args__ = (
        UniqueConstraint("function_name", "qualifier", name="uq_cloud_event_invoke_configs"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    function_name: Mapped[str] = mapped_column(Text)
    # "$LATEST", a version number or an alias name, as the call named it.
    qualifier: Mapped[str] = mapped_column(Text)
    max_retries: Mapped[int | None] = mapped_column(Integer)
    max_age_s: Mapped[int | None] = mapped_column(Integer)
    # An ARN of our SQS queue or of one of our functions, or None.
    on_success: Mapped[str | None] = mapped_column(Text)
    on_failure: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CloudAsyncEvent(Base):
    """One asynchronous call waiting to run, or waiting to be tried again. Deleted once it is
    settled."""

    __tablename__ = "cloud_async_events"

    # The request id the caller gets back.
    id: Mapped[str] = mapped_column(Text, primary_key=True)
    function_name: Mapped[str] = mapped_column(Text)
    # The qualifier the call named: it picks the config of the call.
    qualifier: Mapped[str] = mapped_column(Text)
    # The qualifier the call runs: "$LATEST", a version number or an alias, resolved when the call
    # runs.
    version: Mapped[str] = mapped_column(Text)
    payload: Mapped[bytes] = mapped_column(LargeBinary)
    attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    first_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # When the call is next due: now for a new call, a retry time after a failure, or a claim while
    # it runs.
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
