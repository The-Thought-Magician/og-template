"""The queue of asynchronous calls: a call is kept in Postgres until the worker settles it.

A call is added in the caller's transaction, so it is queued only if the call itself is accepted.
The defaults of Lambda are two retries and six hours of age, used when a function has no config.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.cloud.compute.settings_amazon_async import AsyncSettings
from app.cloud.compute.tables_amazon_async import CloudAsyncEvent, CloudEventInvokeConfig

NO_QUALIFIER = "$LATEST"
DEFAULT_RETRIES = 2
DEFAULT_AGE_S = 21600
_settings: AsyncSettings | None = None


def async_settings() -> AsyncSettings:
    """The settings of the queue, read once from the environment unless a test sets them."""
    global _settings
    if _settings is None:
        _settings = AsyncSettings()
    return _settings


def use_async_settings(settings: AsyncSettings | None) -> None:
    """Sets the settings of the queue. None reads them again from the environment."""
    global _settings
    _settings = settings


@dataclass(frozen=True)
class Rules:
    """What a call is allowed: its retries, its age and its destinations, with the defaults filled
    in."""

    retries: int
    age_s: int
    on_success: str | None
    on_failure: str | None


def rules_of(config: CloudEventInvokeConfig | None) -> Rules:
    """The rules of a call. A missing config gives the defaults; a None field gives that field's
    default."""
    if config is None:
        return Rules(DEFAULT_RETRIES, DEFAULT_AGE_S, None, None)
    retries = DEFAULT_RETRIES if config.max_retries is None else config.max_retries
    age = DEFAULT_AGE_S if config.max_age_s is None else config.max_age_s
    return Rules(retries, age, config.on_success, config.on_failure)


async def config_for(
    session: AsyncSession, name: str, qualifier: str
) -> CloudEventInvokeConfig | None:
    query = select(CloudEventInvokeConfig).where(
        CloudEventInvokeConfig.function_name == name,
        CloudEventInvokeConfig.qualifier == qualifier,
    )
    return await session.scalar(query)


def retry_wait(attempts: int, first_s: int) -> timedelta:
    """The wait before the retry after `attempts` failures: the first wait, then double each time,
    at most an hour."""
    return timedelta(seconds=min(first_s * 2 ** (attempts - 1), 3600))


async def enqueue(
    session: AsyncSession,
    name: str,
    qualifier: str,
    version: str,
    payload: bytes,
    now: datetime,
) -> str:
    """Queues one call to run now, and returns its request id. Refused when the queue is full."""
    settings = async_settings()
    waiting = await session.scalar(select(func.count()).select_from(CloudAsyncEvent))
    if (waiting or 0) >= settings.functions_async_max_queued:
        raise Refused(
            "TooManyRequestsException",
            "This machine is holding the most asynchronous calls it allows: wait for some "
            "to finish.",
            429,
        )
    event_id = str(uuid.uuid4())
    session.add(
        CloudAsyncEvent(
            id=event_id,
            function_name=name,
            qualifier=qualifier,
            version=version,
            payload=payload,
            attempts=0,
            first_at=now,
            run_at=now,
        )
    )
    await session.flush()
    return event_id


async def forget(session: AsyncSession, name: str) -> None:
    """Removes a function's configs and its waiting calls, as a delete of the function does."""
    await session.execute(
        delete(CloudEventInvokeConfig).where(CloudEventInvokeConfig.function_name == name)
    )
    await session.execute(delete(CloudAsyncEvent).where(CloudAsyncEvent.function_name == name))
