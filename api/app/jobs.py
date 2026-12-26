"""Background jobs: name a function with `job`, queue it with `enqueue`.

A job may run more than once, so it must be safe to repeat. `python -m app.worker` runs them.
See docs/jobs.md.
"""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.models import JobOutbox


@dataclass(frozen=True)
class Services:
    """What a job can use."""

    sessions: async_sessionmaker[AsyncSession]
    http: httpx.AsyncClient
    settings: Settings


Job = Callable[[Services, dict[str, object]], Awaitable[None]]
JOBS: dict[str, Job] = {}


def job(name: str) -> Callable[[Job], Job]:
    def register(function: Job) -> Job:
        if name in JOBS:
            raise ValueError(f"A job is already called {name!r}.")
        JOBS[name] = function
        return function

    return register


def message(name: str, data: dict[str, object]) -> str:
    return json.dumps({"job": name, "data": data})


def enqueue(session: AsyncSession, name: str, data: dict[str, object]) -> None:
    """Queue a job when the session's transaction commits, and only then.

    Keep `data` small, such as ids: some queues take no more than 128 KB.
    """
    if name not in JOBS:
        raise ValueError(f"There is no job called {name!r}.")
    session.add(JobOutbox(body=message(name, data)))
