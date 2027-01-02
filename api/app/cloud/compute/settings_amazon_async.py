"""Settings of asynchronous Lambda calls: the queue of calls, their retries and the worker that runs
them.

Every value is off or safe by default. The worker runs only when functions are on and containers are
on.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AsyncSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Calls waiting in the queue at once. A call past this is refused, so the queue cannot grow
    # without end.
    functions_async_max_queued: int = Field(default=10000, ge=1, le=1000000)
    # The wait before the first retry. Each later retry waits twice as long as the one before.
    functions_async_retry_seconds: int = Field(default=60, ge=1, le=3600)
    # How often the worker looks for a call that is due.
    functions_async_poll_seconds: float = Field(default=1.0, ge=0.1, le=60.0)
    # How long a call stays claimed by the worker while it runs. A crash after this time runs the
    # call again.
    functions_async_lease_seconds: int = Field(default=300, ge=10, le=3600)
