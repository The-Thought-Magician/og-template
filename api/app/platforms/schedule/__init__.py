"""Schedules that put a message into the job queue. A platform file has `connect(http)`.

Only services that send into a queue a worker can read: one that calls the app instead,
such as Upstash QStash, is left out.
"""

from typing import Protocol


class Scheduler(Protocol):
    """Every method raises PlatformError."""

    async def put(self, name: str, cron: str, timezone: str, body: str) -> None:
        """Make or replace a schedule that sends `body` to the queue.

        `cron` has the five fields of Unix cron: minute, hour, day, month, day of the week.
        """
        ...

    async def delete(self, name: str) -> None:
        """A schedule that is not there counts as deleted."""
        ...


def five_fields(cron: str) -> list[str]:
    fields = cron.split()
    if len(fields) != 5:
        raise ValueError("A cron line has five fields: minute, hour, day, month, weekday.")
    return fields
